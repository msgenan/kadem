"""Gateway process: two gateways and two fake phones through the real relay (test 4.2-11).

The relay runs in-process on a free port; Opus is a base dependency, Whisper and Piper are fakes
and there is no Mimi, so a full tier-2 line goes straight to tier 3.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pytest
import uvicorn

from kadem.codecs.anlam import Prosody
from kadem.codecs.stt import Transcriber, Word
from kadem.edge.meaning import TextChannel
from kadem.gateway import app as gateway_app
from kadem.gateway import frames as binframes
from kadem.gateway import logsafe
from kadem.gateway.__main__ import parse_config, startup
from kadem.gateway.app import ANNOUNCEMENT, Gateway, GatewayConfig, tone
from kadem.gateway.leg import FRAME_BYTES, SAMPLE_RATE
from kadem.gateway.pairing import Route
from kadem.gateway.seal import TAG_BYTES, LegSeal, SealError
from kadem.relay.server import Relay, create_app

TEXT = "Merhaba, beni duyuyor musun"
KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))
TTS_LEVEL = 3000  # FakeSpeaker's constant sample value


class FakeWhisper:
    def transcribe(self, audio16k: np.ndarray) -> tuple[str, list[Word]]:
        return TEXT, []


class FakeSpeaker:
    def __init__(self) -> None:
        self.said: list[str] = []

    def speak(self, text: str, prosody: Prosody | None = None) -> bytes:
        self.said.append(text)
        return np.full(12_000, TTS_LEVEL, dtype="<i2").tobytes()  # 0.5 s at 24 kHz


def speech(seconds: float) -> bytes:
    """A voice-like 8 kHz signal: a 300 Hz tone whose level moves like syllables (4 Hz)."""
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    env = 0.25 + 0.75 * np.abs(np.sin(2 * np.pi * 4 * t))
    return (8000 * env * np.sin(2 * np.pi * 300 * t)).astype("<i2").tobytes()


def level_at(pcm: bytes, hz: float) -> float:
    """Amplitude of the `hz` component of 8 kHz s16le PCM (no ringback at 300 Hz)."""
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    if x.size == 0:
        return 0.0
    t = np.arange(x.size) / SAMPLE_RATE
    return float(abs(np.dot(x, np.exp(-2j * np.pi * hz * t))) * 2 / x.size)


@dataclass
class Phone:
    """A phone that stays silent, says `speech` when told to, and lives until hung up."""

    leg_id: str
    played: bytearray = field(default_factory=bytearray)
    hung_up: asyncio.Event = field(default_factory=asyncio.Event)
    _say: asyncio.Queue[bytes] = field(default_factory=asyncio.Queue)

    def say(self, pcm: bytes) -> None:
        self._say.put_nowait(pcm)

    async def frames(self) -> AsyncIterator[bytes]:
        loop = asyncio.get_running_loop()
        due, pending = loop.time(), b""
        while not self.hung_up.is_set():
            if not pending and not self._say.empty():
                pending = self._say.get_nowait()
            frame, pending = pending[:FRAME_BYTES].ljust(FRAME_BYTES, b"\0"), pending[FRAME_BYTES:]
            yield frame
            due += 0.02
            await asyncio.sleep(max(0.0, due - loop.time()))

    async def play(self, pcm: bytes) -> None:
        if not self.hung_up.is_set():
            self.played += pcm

    async def hangup(self) -> None:
        self.hung_up.set()


@dataclass
class Rig:
    relay: Relay
    a: Gateway
    b: Gateway
    speakers: dict[str, FakeSpeaker]
    tasks: list[asyncio.Task[Any]]

    def call(self, gw: Gateway, phone: Phone) -> asyncio.Task[None]:
        task = asyncio.create_task(gw.handle_phone(phone))
        self.tasks.append(task)
        return task


@contextlib.asynccontextmanager
async def rig(
    link_kbps: float | None = None,
    kadem: bool = True,
    binary: bool = True,
    whisper: type[FakeWhisper] = FakeWhisper,
    keys: tuple[bytes | None, bytes | None] = (None, None),
) -> AsyncGenerator[Rig]:
    """Two gateways on a real relay; `binary=False`: a relay whose `welcome` never says binary;
    `keys`: the seal keys of gateways A and B."""
    relay = Relay()
    if not binary:
        connect = relay.connect
        relay.connect = lambda name, link, ws, binary=False: connect(name, link, ws)  # type: ignore[method-assign]
    if link_kbps is not None:
        for name in ("a-b", "b-a"):
            relay.link(name).update(relay.clock(), link_kbps=link_kbps)
    server = uvicorn.Server(uvicorn.Config(create_app(relay), port=0, log_level="warning"))
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    speakers = {"a": FakeSpeaker(), "b": FakeSpeaker()}
    gws = []
    for (name, far, route), key in zip(
        (("a", "b", Route("a", "call", "b")), ("b", "a", Route("b", "meet"))), keys, strict=True
    ):
        cfg = GatewayConfig(name, far, route, kadem=kadem, relay_url=f"ws://127.0.0.1:{port}")
        text = TextChannel(Transcriber(backend=whisper(), sample_rate=SAMPLE_RATE), SAMPLE_RATE)
        gws.append(Gateway(cfg, text=text, speaker=speakers[name], seal_key=key))
    tasks = [asyncio.create_task(gw.run(warm=False, serve_phones=False)) for gw in gws]
    try:
        for gw in gws:
            await asyncio.wait_for(gw.connected.wait(), 5)
        yield Rig(relay, gws[0], gws[1], speakers, tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        server.should_exit = True
        await serving


async def until(cond: Any, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.02)


async def meet(r: Rig) -> tuple[Phone, Phone]:
    """Phone 2 waits on B, phone 1 calls A; both directions come up."""
    phone_b, phone_a = Phone("leg-b-07"), Phone("leg-a-42")
    r.call(r.b, phone_b)
    await until(lambda: r.b.pairing.waiting)
    r.call(r.a, phone_a)
    await until(lambda: len(r.relay.calls) == 2 and r.a.inbound and r.b.inbound)
    return phone_a, phone_b


# --- pure parts --------------------------------------------------------------------------------


def test_tone_period_and_level() -> None:
    pcm = np.frombuffer(tone(1.0, 4.0), dtype="<i2").astype(np.float64)
    assert pcm.size == 5 * SAMPLE_RATE
    on, off = pcm[:SAMPLE_RATE], pcm[SAMPLE_RATE:]
    assert not off.any()
    rms_db = 20 * np.log10(np.sqrt(np.mean(on**2)) / 32767)
    assert -21 < rms_db < -19


def test_cli_defaults_pair_a_and_b() -> None:
    a, _ = parse_config(["--name", "a", "--peer-to", "b"])
    b, _ = parse_config(["--name", "b", "--peer-to", "a", "--no-kadem", "--audio-port", "9093"])
    assert a.route == Route("a", "call", "b")
    assert b.route == Route("b", "meet") and not b.kadem and b.audio_port == 9093
    with pytest.raises(SystemExit):
        parse_config(["--name", "a", "--peer-to", "a"])


# --- end to end --------------------------------------------------------------------------------


async def test_tier_1_both_ways_and_a_hangup_ends_both() -> None:
    async with rig() as r:
        phone_a, phone_b = await meet(r)
        assert {c.tier for c in r.relay.calls.values()} == {1}
        heard_a, heard_b = len(phone_a.played), len(phone_b.played)
        phone_a.say(speech(1.5))
        phone_b.say(speech(1.5))
        await asyncio.sleep(2.5)
        assert level_at(bytes(phone_b.played[heard_b:]), 300) > 500
        assert level_at(bytes(phone_a.played[heard_a:]), 300) > 500
        assert not r.speakers["a"].said and not r.speakers["b"].said  # tier 1 is not spoken

        metrics = r.relay.peer_metrics
        await until(lambda: {"gw-a", "gw-b"} <= set(metrics))
        roles = {(leg["dir"], leg["role"]) for leg in metrics["gw-a"]["legs"]}
        assert roles == {("a-b", "tx"), ("b-a", "rx")}

        await phone_a.hangup()
        await until(lambda: phone_b.hung_up.is_set(), timeout=3)
        await until(lambda: not r.relay.calls, timeout=10)
        assert not r.a.pairing.pairs and not r.b.pairing.pairs


async def test_tier_3_text_both_ways_on_a_narrow_link() -> None:
    async with rig(link_kbps=1) as r:  # tiers 1 and 2 do not fit; no Mimi either
        phone_a, phone_b = await meet(r)
        assert {c.tier for c in r.relay.calls.values()} == {3}
        phone_a.say(speech(1.5))
        await until(lambda: r.speakers["b"].said == [TEXT])
        phone_b.say(speech(1.5))
        await until(lambda: r.speakers["a"].said == [TEXT])
        await until(lambda: np.frombuffer(phone_a.played, dtype="<i2").max() > 2000)

        await phone_b.hangup()  # the meet side hangs up this time
        await until(lambda: phone_a.hung_up.is_set(), timeout=3)
        await until(lambda: not r.relay.calls, timeout=10)


async def test_kadem_off_on_a_full_line_plays_busy_and_hangs_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gateway_app, "BUSY_S", 0.3)
    async with rig(link_kbps=1, kadem=False) as r:
        phone_a = Phone("leg-a-42")
        r.call(r.a, phone_a)
        await until(lambda: phone_a.hung_up.is_set())
        assert not r.relay.calls and not r.a.pairing.pairs
        assert level_at(bytes(phone_a.played), 450) > 100  # ringback, then the busy tone


async def test_a_call_with_the_relay_down_gets_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gateway_app, "BUSY_S", 0.2)
    cfg = GatewayConfig("a", "b", Route("a", "call", "b"), relay_url="ws://127.0.0.1:9")
    gw = Gateway(cfg, text=TextChannel(sample_rate=SAMPLE_RATE))  # never connected
    phone = Phone("leg-a-42")
    task = asyncio.create_task(gw.handle_phone(phone))
    await until(lambda: phone.hung_up.is_set())
    await task
    assert not gw.senders and not gw.pairing.pairs


async def test_a_relay_drop_mid_call_ends_both_phones_and_reconnects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gateway_app, "RECONNECT_S", 0.1)
    async with rig() as r:
        phone_a, phone_b = await meet(r)
        client = r.a._client  # pyright: ignore[reportPrivateUsage]
        assert client is not None
        await client.close()  # gw-a loses the relay in the middle of the call
        await until(lambda: phone_a.hung_up.is_set() and phone_b.hung_up.is_set(), timeout=10)
        await until(lambda: not r.relay.calls, timeout=10)
        assert not r.a.pairing.pairs and not r.a.inbound and not r.a.senders
        await until(lambda: not r.b.pairing.pairs, timeout=10)
        await until(lambda: r.a.connected.is_set(), timeout=5)  # back for the next call


class SlowWhisper(FakeWhisper):
    def transcribe(self, audio16k: np.ndarray) -> tuple[str, list[Word]]:
        time.sleep(0.3)  # in a worker thread, like the real one
        return super().transcribe(audio16k)


async def test_shutdown_lets_the_ending_pair_send_its_last_utterance() -> None:
    async with rig(link_kbps=1, whisper=SlowWhisper) as r:  # tier 3: only the text is heard
        phone_a, phone_b = await meet(r)
        phone_a.say(speech(1.5))
        await asyncio.sleep(1.6)  # still mid-utterance for the segmenter
        r.tasks[0].cancel()  # gw-a exits (Ctrl+C)
        await asyncio.gather(r.tasks[0], return_exceptions=True)
        assert phone_a.hung_up.is_set()
        await until(lambda: r.speakers["b"].said == [TEXT])
        await until(lambda: phone_b.hung_up.is_set(), timeout=5)


class StuckWhisper(FakeWhisper):
    def transcribe(self, audio16k: np.ndarray) -> tuple[str, list[Word]]:
        time.sleep(1.0)  # slower than the shutdown bound below
        return super().transcribe(audio16k)


async def test_shutdown_is_bounded_when_whisper_is_slower(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gateway_app, "SHUTDOWN_S", 0.3)
    async with rig(link_kbps=1, whisper=StuckWhisper) as r:
        phone_a, phone_b = await meet(r)
        phone_a.say(speech(1.5))
        await asyncio.sleep(1.6)  # still mid-utterance for the segmenter
        loop = asyncio.get_running_loop()
        started = loop.time()
        r.tasks[0].cancel()
        await asyncio.gather(r.tasks[0], return_exceptions=True)
        assert loop.time() - started < 0.3 + 0.5
        assert not r.a._tasks and not r.a._ending  # pyright: ignore[reportPrivateUsage]
        assert phone_a.hung_up.is_set()
        await until(lambda: phone_b.hung_up.is_set(), timeout=5)  # the relay ends the far side


# --- binary frames (contract 4.3) ----------------------------------------------------------------


def count_binary(relay: Relay) -> list[int]:
    """Count the binary frames the relay takes in from either gateway."""
    seen = [0]
    handle = relay.handle_binary

    def counted(peer: Any, data: bytes) -> None:
        seen[0] += 1
        handle(peer, data)

    relay.handle_binary = counted  # type: ignore[method-assign]
    return seen


@pytest.mark.parametrize("binary", [True, False])
async def test_frames_are_binary_only_when_welcome_says_so(binary: bool) -> None:
    async with rig(binary=binary) as r:
        seen = count_binary(r.relay)
        assert all(gw._client and gw._client.binary == binary for gw in (r.a, r.b))  # pyright: ignore[reportPrivateUsage]
        phone_a, phone_b = await meet(r)
        assert all((c.leg is not None) == binary for c in r.relay.calls.values())
        assert bool(r.a.legs) == binary and bool(r.b.legs) == binary
        heard_a, heard_b = len(phone_a.played), len(phone_b.played)
        phone_a.say(speech(1.5))
        phone_b.say(speech(1.5))
        await asyncio.sleep(2.5)
        assert level_at(bytes(phone_b.played[heard_b:]), 300) > 500
        assert level_at(bytes(phone_a.played[heard_a:]), 300) > 500
        assert seen[0] > 50 if binary else seen[0] == 0  # 1.5 s each way is ~75 tier-1 frames
        await phone_a.hangup()
        await until(lambda: phone_b.hung_up.is_set(), timeout=3)
        await until(lambda: not r.relay.calls, timeout=10)
        assert not r.a.legs and not r.b.legs


async def test_tier_3_text_both_ways_as_binary_frames() -> None:
    async with rig(link_kbps=1) as r:
        seen = count_binary(r.relay)
        phone_a, phone_b = await meet(r)
        assert {c.tier for c in r.relay.calls.values()} == {3}
        phone_a.say(speech(1.5))
        await until(lambda: r.speakers["b"].said == [TEXT])
        phone_b.say(speech(1.5))
        await until(lambda: r.speakers["a"].said == [TEXT])
        assert seen[0] >= 2  # one utterance packet each way
        await phone_b.hangup()
        await until(lambda: phone_a.hung_up.is_set(), timeout=3)


async def test_binary_frame_for_an_unknown_or_bad_leg_is_dropped() -> None:
    cfg = GatewayConfig("b", "a", Route("b", "meet"), relay_url="ws://127.0.0.1:9")
    gw = Gateway(cfg, text=TextChannel(sample_rate=SAMPLE_RATE))
    gw.legs[7] = "x-b-a"
    gw.sunk["x-b-a"] = 0
    await gw.on_binary(binframes.encode(7, 1, 3, "utterance", 0, b"p"))
    await gw.on_binary(binframes.encode(8, 1, 3, "utterance", 0, b"p"))  # no such leg
    await gw.on_binary(b"\x02" + bytes(8))  # another version
    assert gw.sunk["x-b-a"] == 1
    await gw.on_relay({"type": "hangup", "call_id": "x-b-a"})
    assert not gw.legs and "x-b-a" not in gw.sunk


async def test_a_reused_leg_id_routes_to_the_new_call() -> None:
    # The relay frees a `leg` when its call ends and may give it to the next call (4.2).
    cfg = GatewayConfig("b", "a", Route("b", "meet"), relay_url="ws://127.0.0.1:9")
    gw = Gateway(cfg, text=TextChannel(sample_rate=SAMPLE_RATE))
    frame = binframes.encode(5, 1, 3, "utterance", 0, b"p")
    await gw.on_relay({"type": "call_incoming", "call_id": "old", "tier": 3, "leg": 5})
    await gw.on_binary(frame)
    await gw.on_relay({"type": "hangup", "call_id": "old"})
    assert not gw.legs
    await gw.on_binary(frame)  # the freed id, before any new call: dropped
    await gw.on_relay({"type": "call_incoming", "call_id": "new", "tier": 3, "leg": 5})
    await gw.on_binary(frame)
    assert gw.legs == {5: "new"} and gw.sunk == {"new": 1}
    # A lost hangup: the next call with the same id still takes the frames.
    await gw.on_relay({"type": "call_incoming", "call_id": "next", "tier": 3, "leg": 5})
    await gw.on_binary(frame)
    assert gw.legs == {5: "next"} and gw.sunk == {"new": 1, "next": 1}


# --- seal and opening announcement (G11, #132) -----------------------------------------------


def capture_binary(relay: Relay) -> list[tuple[str, binframes.BinFrame]]:
    """Every binary frame the relay takes in, with the call id of its `leg`."""
    seen: list[tuple[str, binframes.BinFrame]] = []
    handle = relay.handle_binary

    def captured(peer: Any, data: bytes) -> None:
        frame = binframes.decode(data)
        seen.append((relay.legs.get(frame.leg, ""), frame))
        handle(peer, data)

    relay.handle_binary = captured  # type: ignore[method-assign]
    return seen


def tts_heard(pcm: bytes | bytearray) -> bool:
    """FakeSpeaker's constant level reached the phone (ringback and Opus speech never sit there)."""
    x = np.frombuffer(bytes(pcm), dtype="<i2")
    return int(np.count_nonzero(np.abs(x.astype(np.int32) - TTS_LEVEL) < 100)) > 1000


async def test_sealed_tier_1_both_ways_with_the_opening_announcement() -> None:
    async with rig(keys=(KEY, KEY)) as r:
        seen = capture_binary(r.relay)
        phone_a, phone_b = await meet(r)
        await until(lambda: tts_heard(phone_a.played) and tts_heard(phone_b.played))
        assert r.speakers["a"].said == [ANNOUNCEMENT] and r.speakers["b"].said == [ANNOUNCEMENT]
        heard_a, heard_b = len(phone_a.played), len(phone_b.played)
        phone_a.say(speech(1.5))
        phone_b.say(speech(1.5))
        await asyncio.sleep(2.5)
        assert level_at(bytes(phone_b.played[heard_b:]), 300) > 500
        assert level_at(bytes(phone_a.played[heard_a:]), 300) > 500
        assert all(rx.receiver.unopened == 0 for gw in (r.a, r.b) for rx in gw.inbound.values())

        # What crossed the relay opens with the key for its own leg only.
        audio = [(cid, f) for cid, f in seen if f.kind == "audio" and f.seq < 2**16]
        assert {cid for cid, _ in audio} == set(r.relay.calls)
        for cid, f in audio[:20]:
            plain = LegSeal(KEY, cid).open(f.seq, f.payload, tier=f.tier, kind=f.kind)
            assert len(f.payload) == len(plain) + TAG_BYTES
            with pytest.raises(SealError):
                LegSeal(OTHER_KEY, cid).open(f.seq, f.payload, tier=f.tier, kind=f.kind)

        await phone_a.hangup()
        await until(lambda: phone_b.hung_up.is_set(), timeout=3)
        await until(lambda: not r.relay.calls, timeout=10)


async def test_sealed_tier_3_text_both_ways() -> None:
    async with rig(link_kbps=1, keys=(KEY, KEY)) as r:
        phone_a, phone_b = await meet(r)
        assert {c.tier for c in r.relay.calls.values()} == {3}
        phone_a.say(speech(1.5))
        await until(lambda: r.speakers["b"].said == [ANNOUNCEMENT, TEXT])
        phone_b.say(speech(1.5))
        await until(lambda: r.speakers["a"].said == [ANNOUNCEMENT, TEXT])
        await phone_b.hangup()
        await until(lambda: phone_a.hung_up.is_set(), timeout=3)


async def test_a_wrong_key_drops_every_frame() -> None:
    async with rig(keys=(KEY, OTHER_KEY)) as r:
        phone_a, phone_b = await meet(r)
        heard_a, heard_b = len(phone_a.played), len(phone_b.played)
        phone_a.say(speech(1.5))
        phone_b.say(speech(1.5))
        await asyncio.sleep(2.5)
        assert level_at(bytes(phone_b.played[heard_b:]), 300) < 50
        assert level_at(bytes(phone_a.played[heard_a:]), 300) < 50
        assert all(rx.receiver.unopened > 10 for gw in (r.a, r.b) for rx in gw.inbound.values())
        assert all(rx.receiver.frames_in == 0 for gw in (r.a, r.b) for rx in gw.inbound.values())
        await phone_a.hangup()
        await until(lambda: phone_b.hung_up.is_set(), timeout=3)


async def test_no_key_no_announcement() -> None:
    async with rig() as r:
        phone_a, phone_b = await meet(r)
        await asyncio.sleep(1.0)
        assert not r.speakers["a"].said and not r.speakers["b"].said
        assert not tts_heard(phone_a.played) and not tts_heard(phone_b.played)
        await phone_a.hangup()
        await until(lambda: phone_b.hung_up.is_set(), timeout=3)


def test_startup_reads_the_key_and_installs_the_log_filter(
    caplog: pytest.LogCaptureFixture,
) -> None:
    root = logging.getLogger()
    before = {h: list(h.filters) for h in root.handlers}
    try:
        assert startup({"KADEM_GATEWAY_KEY": KEY.hex()}) == KEY
        assert root.handlers
        for h in root.handlers:
            assert any(isinstance(f, logsafe.NumberFilter) for f in h.filters)
        with caplog.at_level(logging.WARNING):
            assert startup({}) is None
        assert "KADEM_GATEWAY_KEY is not set" in caplog.text
        bad = "zz" * 32
        with pytest.raises(SystemExit) as exc:
            startup({"KADEM_GATEWAY_KEY": bad})
        assert bad not in str(exc.value) and "KADEM_GATEWAY_KEY" in str(exc.value)
    finally:
        for h, filters in before.items():
            h.filters[:] = filters
