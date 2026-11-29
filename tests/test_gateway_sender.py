"""Gateway sender leg on an in-memory relay: VAD-gated audio, text, tiers, Mimi pool, hangup."""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import logging
import threading
import time
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, ClassVar

import numpy as np
import pytest

from kadem.codecs import anlam
from kadem.codecs.anlam import AnlamFields, Counts, Location, Prosody
from kadem.codecs.bitpack import NUM_CODEBOOKS, WIDE_CODEBOOKS, payload_size
from kadem.codecs.neural import PAYLOAD_BYTES_PCM
from kadem.codecs.opus import BITRATE, WIDE_BITRATE, OpusDecoder, OpusEncoder, TwoRateOpus
from kadem.codecs.stt import Transcriber, Word
from kadem.codecs.telephony import PHONE_FRAME_S
from kadem.edge import relay_client as rc
from kadem.edge.meaning import TextChannel
from kadem.edge.tier_select import SelectConfig
from kadem.gateway import frames
from kadem.gateway import sender as sender_mod
from kadem.gateway.fakephone import FakePhone
from kadem.gateway.leg import FRAME_BYTES, SAMPLE_RATE
from kadem.gateway.mimi_pool import MimiPool
from kadem.gateway.receiver import Receiver
from kadem.gateway.seal import TAG_BYTES, LegSeal
from kadem.gateway.segmenter import ONSET_S, PAD_S, EchoGate
from kadem.gateway.sender import BOTTOM, SenderLeg, is_line_noise, phone_packet

TEXT = "Merhaba, beni duyuyor musun"


@dataclass
class MemoryRelay:
    """Answers like the relay (contract 4.2-4.3) and hands the replies to the leg in order."""

    full_tiers: tuple[int, ...] = ()  # call_busy no_capacity for these tiers
    refuse_tiers: tuple[int, ...] = ()  # tier_busy no_capacity for these tiers
    drop: bool = False  # ack every frame as dropped
    received: list[dict[str, Any]] = field(default_factory=list)
    replies: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)

    async def send(self, msg: dict[str, Any]) -> None:
        self.received.append(msg)
        cid, kind = msg.get("call_id"), msg["type"]
        if kind == "call_request":
            busy = msg["tier"] in self.full_tiers
            reply = {"type": "call_busy", "reason": "no_capacity"} if busy else {}
            reply = reply or {"type": "call_accepted"}
            await self.replies.put({**reply, "call_id": cid, "tier": msg["tier"]})
        elif kind == "tier_change":
            refused = msg["tier"] in self.refuse_tiers
            reply = {"type": "tier_busy", "reason": "no_capacity"} if refused else {}
            reply = reply or {"type": "tier_accepted"}
            await self.replies.put({**reply, "call_id": cid, "tier": msg["tier"]})
        elif kind == "frame":
            ack = {"type": "ack", "call_id": cid, "seq": msg["seq"], "delivered": not self.drop}
            await self.replies.put({**ack, "t_deliver_ms": msg["t_send_ms"] + 90})

    async def pump(self, leg: SenderLeg) -> None:
        while True:
            await leg.handle(await self.replies.get())

    def of_type(self, kind: str) -> list[dict[str, Any]]:
        return [m for m in self.received if m["type"] == kind]

    def frames(self, kind: str) -> list[dict[str, Any]]:
        return [f for f in self.of_type("frame") if f["kind"] == kind]


class FakeWhisper:
    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, audio16k: np.ndarray) -> tuple[str, list[Word]]:
        self.calls += 1
        return TEXT, []


class FakeMimi:
    """Stands in for the tier-2 encoder: one payload per 320 ms of 24 kHz PCM, 45 bytes with 8
    codebooks, 89 with 16."""

    def __init__(self, model: Any) -> None:
        self.model = model
        self.buf = 0
        self.codebooks = NUM_CODEBOOKS

    def encode_frames(self, pcm: bytes) -> list[bytes]:
        self.buf += len(pcm)
        n, self.buf = divmod(self.buf, PAYLOAD_BYTES_PCM)
        return [b"\x04" + bytes(payload_size(4, self.codebooks) - 1)] * n


class FakeModel:
    def reset_streaming(self) -> None:
        pass


QUICK = SelectConfig(settle_ms=0, min_frames=3, tail_lost_bad=3, up_hold_ms=60_000)


@pytest.fixture
async def relay() -> AsyncIterator[MemoryRelay]:
    yield MemoryRelay()


async def until(cond: Any, timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


def speech(seconds: float) -> np.ndarray:
    """A voice-like 8 kHz signal: a 300 Hz tone whose level moves like syllables (4 Hz)."""
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    env = 0.25 + 0.75 * np.abs(np.sin(2 * np.pi * 4 * t))
    return (8000 * env * np.sin(2 * np.pi * 300 * t)).astype(np.int16)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(SAMPLE_RATE * seconds), dtype=np.int16)


async def say(leg: SenderLeg, *parts: np.ndarray) -> None:
    pcm = np.concatenate(parts).tobytes()
    for i in range(0, len(pcm), FRAME_BYTES):  # 20 ms frames, as a phone leg delivers them
        await leg.push(pcm[i : i + FRAME_BYTES])


@dataclass
class Rig:
    relay: MemoryRelay
    leg: SenderLeg
    whisper: FakeWhisper
    pool: MimiPool
    pump: asyncio.Task[None]

    async def close(self) -> None:
        await self.leg.close()
        self.pump.cancel()


async def rig(relay: MemoryRelay, **kw: Any) -> Rig:
    whisper = FakeWhisper()
    pool = MimiPool(size=1, load=FakeModel)
    text = TextChannel(Transcriber(backend=whisper, sample_rate=SAMPLE_RATE), SAMPLE_RATE)
    args: dict[str, Any] = {
        "pair": "a-153402",
        "direction": "a-b",
        "to": "gw-b",
        "caller_id": "**42",
        "label": "Telefon A",
        "dial": "202",
        "text": text,
        "mimi": pool,
        "mimi_encoder": FakeMimi,
        "select": QUICK,
        "opus_wide_bps": BITRATE,  # one tier-1 rate; the wide step has its own tests below
        "mimi_wide_k": NUM_CODEBOOKS,  # one tier-2 step; the codebook step has its own tests
    }
    leg = SenderLeg(relay.send, **(args | kw))
    pump = asyncio.create_task(relay.pump(leg))
    await leg.start()
    return Rig(relay, leg, whisper, pool, pump)


# --- pure parts --------------------------------------------------------------------------------


def test_call_request_gateway_fields() -> None:
    plain = rc.call_request("mac-1", 1, True, True, "mac", "Canlı arayan")
    assert set(plain) == {"type", "call_id", "to", "tier", "kadem", "live", "caller"}
    req = rc.call_request(
        "a-1-a-b", 2, True, False, "**42", "A", to="gw-b", pair="a-1", direction="a-b", dial="202"
    )
    assert req["to"] == "gw-b" and req["tier"] == 2 and req["live"] is False
    assert (req["pair"], req["dir"], req["dial"]) == ("a-1", "a-b", "202")
    reverse = rc.call_request("a-1-b-a", 1, True, True, "**17", "B", to="gw-a", pair="a-1")
    assert "dial" not in reverse and "dir" not in reverse


def test_phone_packet_keeps_only_prosody_and_text() -> None:
    full = AnlamFields(
        location=Location(4098100, 2872150),
        counts=Counts(people=2),
        prosody=Prosody(rate=120, pitch=90, energy=80, emphasis=(True, False)),
        text=TEXT,
    )
    out = anlam.decode(phone_packet(anlam.encode(full)))
    assert out.location is None and out.counts is None
    assert out.prosody == full.prosody and out.text == TEXT


def test_line_noise_is_not_speech() -> None:
    rng = np.random.default_rng(1)
    hiss = (rng.standard_normal(SAMPLE_RATE * 3) * 0.03).astype(np.float32)  # about -30 dBFS
    assert is_line_noise(hiss, SAMPLE_RATE)
    voice = speech(2.0).astype(np.float32) / 32768
    assert not is_line_noise(voice, SAMPLE_RATE)


# --- the leg against the relay ------------------------------------------------------------------


async def test_dial_carries_the_pair_fields(relay: MemoryRelay) -> None:
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    (req,) = relay.of_type("call_request")
    assert req["call_id"] == "a-153402-a-b" and req["to"] == "gw-b" and req["tier"] == 1
    assert (req["pair"], req["dir"], req["dial"], req["kadem"]) == ("a-153402", "a-b", "202", True)
    assert req["caller"] == {"id": "**42", "label": "Telefon A"}
    await r.close()


async def test_tier1_sends_all_the_time_like_a_plain_call(relay: MemoryRelay) -> None:
    """#176: no VAD gating in tier 1, so the far side never hears the line switch on and off."""
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    await say(r.leg, silence(1.0))
    assert len(relay.frames("audio")) == 16  # silence too: 1.0 s in 60 ms frames, 40 ms pending

    await say(r.leg, speech(1.0), silence(1.0))
    await until(lambda: len(relay.frames("utterance")) == 1)
    audio = relay.frames("audio")
    assert audio and all(f["tier"] == 1 for f in audio)
    assert [f["seq"] for f in relay.of_type("frame")] == list(
        range(1, len(relay.of_type("frame")) + 1)
    )
    decoder = OpusDecoder()
    played = sum(len(decoder.decode_frame(rc.frame_payload(f))) for f in audio) / 2 / 24_000
    assert played == pytest.approx(3.0, abs=0.02)  # everything that was said, no pre-roll
    assert r.leg._preroll == deque()  # pyright: ignore[reportPrivateUsage]

    packet = anlam.decode(rc.frame_payload(relay.frames("utterance")[0]))
    assert packet.text == TEXT and packet.prosody is not None
    assert packet.location is None and packet.counts is None
    assert relay.frames("intro") == []
    await r.close()


async def test_tier2_sends_only_while_speaking_with_a_short_pre_roll(relay: MemoryRelay) -> None:
    """Tier 2 keeps the VAD gating (K3); a spurt starts with 60 ms + the onset of pre-roll (#144),
    which the far side plays the whole spurt late by."""
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    relay.drop = True
    await say(r.leg, speech(0.6))
    await until(lambda: r.leg.tier == 2)
    relay.drop = False
    await say(r.leg, silence(1.0))  # the utterance ends (hangover), its last frame is padded
    sent = len(relay.frames("audio"))
    assert r.leg._pending_pcm == 0  # pyright: ignore[reportPrivateUsage]
    await say(r.leg, silence(1.0))
    assert len(relay.frames("audio")) == sent  # silence sends nothing in tier 2
    await say(r.leg, speech(0.3))  # still speaking: no hangover, no flush yet
    # 120 ms of pre-roll (60 ms before the onset, the 60 ms onset) + the 240 ms after it:
    # one 320 ms Mimi payload out, 40 ms pending
    assert round(sender_mod.AUDIO_PAD_S + ONSET_S, 3) == 0.12
    assert len(relay.frames("audio")) == sent + 1
    assert r.leg._pending_pcm == round(0.04 * 48_000)  # pyright: ignore[reportPrivateUsage]
    await r.close()


async def test_echo_gate_keeps_the_far_side_out(relay: MemoryRelay) -> None:
    gate = EchoGate()
    r = await rig(relay, gate=gate, monotonic=lambda: 0.0)
    await until(lambda: r.leg.state == "connected")
    gate.played(0.0, 10.0)  # the far side is being played into this phone
    await say(r.leg, speech(1.0), silence(1.0))
    await asyncio.sleep(0.05)
    assert relay.frames("utterance") == [] and r.whisper.calls == 0
    decoder = OpusDecoder()  # tier 1 goes on sending (#176), but the echo leaves as silence
    pcm = b"".join(decoder.decode_frame(rc.frame_payload(f)) for f in relay.frames("audio"))
    assert pcm and np.abs(np.frombuffer(pcm, dtype="<i2")).max() < 100
    await r.close()


async def test_sender_tells_the_echo_gate_while_its_caller_speaks(relay: MemoryRelay) -> None:
    gate = EchoGate()  # #201: the receiver holds the far side's TTS while this is set
    r = await rig(relay, gate=gate, monotonic=lambda: 100.0)
    await until(lambda: r.leg.state == "connected")
    assert not gate.near_speaking
    await say(r.leg, speech(1.0))
    assert gate.near_speaking
    await say(r.leg, silence(1.0))
    assert not gate.near_speaking
    await say(r.leg, speech(1.0))
    await r.close()
    assert not gate.near_speaking  # a hangup does not leave the far side's TTS held


async def test_line_noise_at_call_start_is_not_transcribed(relay: MemoryRelay) -> None:
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    rng = np.random.default_rng(2)
    hiss = (rng.standard_normal(SAMPLE_RATE * 6) * 1000).astype(np.int16)  # about -30 dBFS
    await say(r.leg, hiss)
    await asyncio.sleep(0.05)
    assert r.whisper.calls == 0 and relay.frames("utterance") == []
    await r.close()


async def test_bad_link_steps_down_1_2_3_and_frees_mimi(relay: MemoryRelay) -> None:
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    relay.drop = True
    await say(r.leg, speech(0.6))
    await until(lambda: r.leg.tier == 2)
    assert r.pool.in_use == 1 and r.leg.metrics()["verdict"] == "bad"

    await say(r.leg, speech(1.5))
    await until(lambda: r.leg.tier == 3)
    assert [c["tier"] for c in relay.of_type("tier_change")] == [2, 3]
    assert {f["tier"] for f in relay.frames("audio")} == {1, 2}
    assert r.pool.in_use == 1  # tier 3 keeps the Mimi stream for the way back up (#145)

    sent = len(relay.frames("audio"))
    await say(r.leg, speech(1.0), silence(1.0))
    await until(lambda: len(relay.frames("utterance")) >= 1)
    assert len(relay.frames("audio")) == sent  # tier 3: text only
    m = r.leg.metrics()
    assert (m["role"], m["dir"], m["tier"], m["kadem"]) == ("tx", "a-b", 3, True)
    assert m["tx_frames"] == len(relay.of_type("frame")) and m["loss_pct"] == 100
    await r.close()


async def test_a_good_link_climbs_back(relay: MemoryRelay) -> None:
    cfg = SelectConfig(settle_ms=0, min_frames=3, tail_lost_bad=3, up_hold_ms=300)
    r = await rig(relay, select=cfg)
    await until(lambda: r.leg.state == "connected")
    relay.drop = True
    await say(r.leg, speech(0.6))
    await until(lambda: r.leg.tier == 2)
    relay.drop = False
    await until(lambda: r.leg.tier == 1)
    assert [c["tier"] for c in relay.of_type("tier_change")][:2] == [2, 1]
    assert r.pool.in_use == 0
    await r.close()


async def test_full_line_redials_lower_with_the_same_call_id(relay: MemoryRelay) -> None:
    relay.full_tiers = (1, 2)
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    reqs = relay.of_type("call_request")
    assert [q["tier"] for q in reqs] == [1, 2, 3]
    assert {q["call_id"] for q in reqs} == {"a-153402-a-b"}
    assert r.leg.tier == 3 and r.pool.in_use == 0
    await r.close()


async def test_no_free_mimi_model_goes_to_tier_3(relay: MemoryRelay) -> None:
    r = await rig(relay)
    taken = r.pool.acquire()  # the receiver leg holds the only model
    await until(lambda: r.leg.state == "connected")
    relay.drop = True
    await say(r.leg, speech(0.6))
    await until(lambda: r.leg.tier == 3)
    assert [c["tier"] for c in relay.of_type("tier_change")] == [3]
    assert r.leg.metrics()["codec_ready"]["2"] is False
    r.pool.release(taken)
    await r.close()


async def test_kadem_off_stays_in_tier_1_and_busy_ends(relay: MemoryRelay) -> None:
    r = await rig(relay, kadem=False)
    await until(lambda: r.leg.state == "connected")
    relay.drop = True
    await say(r.leg, speech(1.0), silence(1.0))
    await until(lambda: r.leg.metrics()["verdict"] == "bad")
    assert relay.of_type("tier_change") == [] and r.leg.tier == 1
    assert relay.frames("utterance") == [] and r.whisper.calls == 0  # Kadem off: audio only
    await r.close()

    busy = MemoryRelay(full_tiers=(1,))
    r = await rig(busy, kadem=False)
    await until(lambda: r.leg.done.is_set())
    assert (r.leg.state, r.leg.reason) == ("busy", "no_capacity")
    assert len(busy.of_type("call_request")) == 1
    await r.close()


async def test_hangup_sends_the_last_utterance_first(relay: MemoryRelay) -> None:
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    relay.drop = True
    await say(r.leg, speech(0.6))
    await until(lambda: r.leg.tier == 2)
    relay.drop = False
    await say(r.leg, speech(1.0))  # still talking when the phone hangs up
    await r.leg.close()
    kinds = [m.get("kind", m["type"]) for m in relay.received if m["type"] in ("frame", "hangup")]
    assert kinds[-2:] == ["utterance", "hangup"]
    assert r.leg.state == "ended" and r.pool.in_use == 0
    r.pump.cancel()


class BlockedWhisper(FakeWhisper):
    """A Whisper that does not finish until `release` is set (it runs in a worker thread)."""

    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()

    def transcribe(self, audio16k: np.ndarray) -> tuple[str, list[Word]]:
        self.release.wait(5.0)
        return super().transcribe(audio16k)


async def test_hangup_ends_as_soon_as_the_text_channel_is_empty(
    relay: MemoryRelay, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sender_mod, "TEXT_DRAIN_S", 30.0)  # a fixed wait would show at once
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    await say(r.leg, speech(1.0))  # still talking when the phone hangs up
    loop = asyncio.get_running_loop()
    started = loop.time()
    await r.leg.close()
    assert loop.time() - started < 2.0
    assert relay.frames("utterance") and relay.received[-1]["type"] == "hangup"
    r.pump.cancel()


async def test_hangup_gives_up_on_a_slow_whisper_and_says_so(
    relay: MemoryRelay, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(sender_mod, "TEXT_DRAIN_S", 0.2)
    whisper = BlockedWhisper()
    text = TextChannel(Transcriber(backend=whisper, sample_rate=SAMPLE_RATE), SAMPLE_RATE)
    r = await rig(relay, text=text)
    await until(lambda: r.leg.state == "connected")
    await say(r.leg, speech(1.0))
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        with caplog.at_level(logging.WARNING, logger="kadem.gateway.sender"):
            await r.leg.close()
    finally:
        whisper.release.set()
    assert loop.time() - started < 2.0  # bounded by TEXT_DRAIN_S (+ the acks already in)
    assert not relay.frames("utterance") and relay.received[-1]["type"] == "hangup"
    lost = [rec for rec in caplog.records if "not sent" in rec.getMessage()]
    assert len(lost) == 1 and TEXT not in lost[0].getMessage()
    assert r.leg.state == "ended"
    r.pump.cancel()


async def tier(leg: SenderLeg, n: int) -> None:
    """Move the leg to tier `n` as an accepted `tier_change` would (MemoryRelay accepts it)."""
    await leg._change_tier(n)  # pyright: ignore[reportPrivateUsage]
    await until(lambda: leg.tier == n)


async def test_heard_speech_is_not_read_again_after_a_step_down_to_3(relay: MemoryRelay) -> None:
    # #145: Whisper finishes after the step down; the utterance's audio already went as tier 2,
    # so its text goes as tier 2 too and the far side does not read it aloud over what it heard.
    whisper = BlockedWhisper()
    text = TextChannel(Transcriber(backend=whisper, sample_rate=SAMPLE_RATE), SAMPLE_RATE)
    r = await rig(relay, text=text)
    await until(lambda: r.leg.state == "connected")
    await tier(r.leg, 2)
    await say(r.leg, speech(1.0), silence(1.0))  # cut and sent as audio, text still in Whisper
    await tier(r.leg, 3)
    whisper.release.set()
    await until(lambda: len(relay.frames("utterance")) == 1)
    assert relay.frames("utterance")[0]["tier"] == 2
    assert {f["tier"] for f in relay.frames("audio")} == {2}

    await say(r.leg, speech(1.0), silence(1.0))  # spoken in tier 3: no audio, read aloud
    await until(lambda: len(relay.frames("utterance")) == 2)
    assert relay.frames("utterance")[1]["tier"] == 3
    await r.close()


@dataclass
class Heard:
    """What the far side gets of one leg, in 20 ms phone frames (the segmenter's clock)."""

    audio: set[int] = field(default_factory=set)  # frames that left as audio
    text: list[tuple[set[int], int]] = field(default_factory=list)  # (frames, tier) per utterance

    def read(self) -> set[int]:  # tier-3 utterances: read aloud
        return set().union(*(frames for frames, t in self.text if t == BOTTOM))

    def spoken(self) -> set[int]:
        return set().union(*(frames for frames, _ in self.text))


def listen(leg: SenderLeg) -> Heard:
    """Record which phone frames go out as audio and which as each utterance's text."""
    heard, seg = Heard(), leg._segmenter  # pyright: ignore[reportPrivateUsage]
    encode, transcribe = leg._encode, leg._transcribe  # pyright: ignore[reportPrivateUsage]

    async def _encode(chunks: list[bytes], *, end: bool) -> bool:
        now = seg._t  # pyright: ignore[reportPrivateUsage]
        sent = await encode(chunks, end=end)
        if sent:
            heard.audio.update(range(now - len(chunks), now))
        return sent

    def _transcribe(speech: Any, tier: int) -> None:
        first = round(speech.start_s / 0.02)
        heard.text.append((set(range(first, round(speech.end_s / 0.02))), tier))
        transcribe(speech, tier)

    leg._encode = _encode  # type: ignore[method-assign]
    leg._transcribe = _transcribe  # type: ignore[method-assign]
    return heard


# The pre-roll (AUDIO_PAD_S + onset) is shorter than the segmenter's lead pad (PAD_S): an
# utterance's first few frames are padding that never leaves as audio, by design (#154).
LEAD_FRAMES = round((PAD_S - sender_mod.AUDIO_PAD_S) / 0.02) + 1


async def test_step_down_to_3_mid_utterance_cuts_it_without_repeat_or_loss(
    relay: MemoryRelay,
) -> None:
    # Tour 1 (#151): the head of the cut utterance was heard as Mimi, then all of it was read.
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    heard = listen(r.leg)
    await tier(r.leg, 2)
    await say(r.leg, speech(1.0))
    await tier(r.leg, 3)  # mid-utterance
    await say(r.leg, speech(1.0), silence(1.0))
    await until(lambda: len(relay.frames("utterance")) == 2)
    assert [f["tier"] for f in relay.frames("utterance")] == [2, 3]  # heard part, read part
    twice = heard.audio & heard.read()
    assert len(twice) <= round(sender_mod.DOWN_LOOKBACK_S / 0.02)  # at most the cut's lookback
    lost = heard.spoken() - heard.audio - heard.read()
    assert len(lost) <= LEAD_FRAMES and min(lost, default=0) < 10  # only the lead pad
    await r.close()


async def test_step_up_from_3_mid_utterance_cuts_it_at_a_pause(relay: MemoryRelay) -> None:
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    await tier(r.leg, 2)
    await tier(r.leg, 3)
    heard = listen(r.leg)
    await say(r.leg, speech(0.8))
    await tier(r.leg, 2)  # back up while the caller is still talking
    await say(r.leg, speech(1.0), silence(1.0))
    await until(lambda: len(relay.frames("utterance")) == 2)
    assert [f["tier"] for f in relay.frames("utterance")] == [3, 2]  # read part, heard part
    assert not heard.audio & heard.read()  # nothing twice
    lost = heard.spoken() - heard.audio - heard.read()
    assert len(lost) <= LEAD_FRAMES  # only the lead pad
    first_audio = min(heard.audio)
    assert first_audio - 40 <= round(sender_mod.UP_WAIT_S / 0.02)  # audio within UP_WAIT_S
    assert {f["tier"] for f in relay.frames("audio")} == {2}
    assert r.pool.in_use == 1  # the same Mimi stream all along (pool of one)
    await r.close()
    assert r.pool.in_use == 0


async def test_step_up_cuts_at_the_first_word_gap(relay: MemoryRelay) -> None:
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    await tier(r.leg, 2)
    await tier(r.leg, 3)
    heard = listen(r.leg)
    await say(r.leg, speech(0.8))
    await tier(r.leg, 2)
    await say(r.leg, speech(0.1), silence(0.04), speech(1.0), silence(1.0))  # a gap after 0.1 s
    await until(lambda: len(relay.frames("utterance")) == 2)
    assert min(heard.audio) == 40 + 5 + 1  # the frame after the first gap frame
    assert not heard.audio & heard.read()
    await r.close()


async def test_a_too_short_head_is_not_cut_off(relay: MemoryRelay) -> None:
    # Under MIN_SPEECH_S before the change: no utterance can be made of it, so nothing is cut;
    # the whole utterance is read (down) and nothing of it is lost.
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    await tier(r.leg, 2)
    await say(r.leg, speech(0.1))
    await tier(r.leg, 3)
    await say(r.leg, speech(1.0), silence(1.0))
    await until(lambda: len(relay.frames("utterance")) == 1)
    assert relay.frames("utterance")[0]["tier"] == 3
    await r.close()


async def test_up_from_3_in_a_long_utterance_starts_audio_at_its_next_cut(
    relay: MemoryRelay, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sender_mod, "MAX_UTTERANCE_S", 1.0)
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    await tier(r.leg, 2)
    await tier(r.leg, 3)
    await say(r.leg, speech(0.5))
    await tier(r.leg, 2)
    await say(r.leg, speech(2.5), silence(1.0))  # one stretch of talk, cut into 1 s pieces
    await until(lambda: len(relay.frames("utterance")) >= 3)
    tiers = [f["tier"] for f in relay.frames("utterance")]
    assert tiers[0] == 3 and set(tiers[1:]) == {2}  # read, then heard from the first cut on
    assert relay.frames("audio")
    await r.close()


async def test_far_hangup_ends_the_leg_and_run_stops(relay: MemoryRelay) -> None:
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")

    async def phone() -> AsyncIterator[bytes]:
        while True:
            yield bytes(FRAME_BYTES)
            await asyncio.sleep(0.02)

    runner = asyncio.create_task(r.leg.run(phone()))
    await relay.replies.put({"type": "hangup", "call_id": r.leg.call_id})
    await asyncio.wait_for(runner, 2.0)
    assert (r.leg.state, r.leg.reason) == ("ended", "far_hangup")
    assert relay.of_type("hangup") == []  # the far side already ended it
    r.pump.cancel()


async def test_relay_gone_at_hangup_still_ends_the_leg(relay: MemoryRelay) -> None:
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    relay.drop = True
    await say(r.leg, speech(0.6))
    await until(lambda: r.leg.tier == 2)
    relay.drop = False
    await say(r.leg, speech(0.5))  # tier 2: a partial Mimi frame is still pending
    assert r.leg._pending_pcm > 0  # pyright: ignore[reportPrivateUsage]

    async def gone(msg: dict[str, Any]) -> None:
        raise ConnectionError("relay closed")

    r.leg._send = gone  # pyright: ignore[reportPrivateUsage]
    await r.leg.close()  # the phone hangs up after the relay went away
    assert r.leg.done.is_set() and r.pool.in_use == 0
    r.pump.cancel()


@dataclass
class HeldAckRelay(MemoryRelay):
    """Holds frame acks while `hold` is set, like a relay whose link queue is still draining."""

    hold: bool = False
    held: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

    async def send(self, msg: dict[str, Any]) -> None:
        if not (self.hold and msg["type"] == "frame"):
            return await super().send(msg)
        self.received.append(msg)
        ack = {"type": "ack", "call_id": msg["call_id"], "seq": msg["seq"], "delivered": True}
        self.held.append({**ack, "t_deliver_ms": msg["t_send_ms"] + 90})

    async def release(self) -> None:
        for ack in self.held:
            await self.replies.put(ack)
        self.held.clear()


async def test_hangup_waits_for_the_acks_of_tier1_frames_in_flight() -> None:
    """#176: tier 1 always has frames in flight; a normal hangup still lets them arrive."""
    relay = HeldAckRelay()
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    relay.hold = True
    await say(r.leg, silence(0.5))  # silence leaves too in tier 1; no acks yet
    assert relay.held
    closing = asyncio.create_task(r.leg.close())
    await asyncio.sleep(0.2)
    assert not closing.done() and relay.of_type("hangup") == []
    await relay.release()
    await asyncio.wait_for(closing, 1.0)
    assert len(relay.of_type("hangup")) == 1
    r.pump.cancel()


async def test_hangup_after_the_relay_is_lost_does_not_wait_for_acks() -> None:
    relay = HeldAckRelay()
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    relay.hold = True
    await say(r.leg, silence(0.5))
    r.leg.relay_up = False  # the gateway saw the relay connection go
    start = time.monotonic()
    await r.leg.close()
    assert time.monotonic() - start < sender_mod.ACK_DRAIN_S / 3 and r.leg.done.is_set()
    r.pump.cancel()


async def test_step_up_from_tier2_sends_all_the_time_again(relay: MemoryRelay) -> None:
    """#176: gating starts on a step down 1 -> 2 and ends on a step up 2 -> 1."""
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    relay.drop = True
    await say(r.leg, speech(0.6))
    await until(lambda: r.leg.tier == 2)
    relay.drop = False
    await say(r.leg, silence(1.0))
    sent = len(relay.frames("audio"))
    await say(r.leg, silence(0.6))
    assert len(relay.frames("audio")) == sent  # tier 2: silence sends nothing
    assert await r.leg._change_tier(1)  # pyright: ignore[reportPrivateUsage]
    await until(lambda: r.leg.tier == 1)
    await say(r.leg, silence(0.6))
    tier1 = relay.frames("audio")[sent:]
    assert len(tier1) == 10 and all(f["tier"] == 1 for f in tier1)  # 0.6 s in 60 ms frames
    await r.close()


# --- binary frames (contract 4.3, #105) ----------------------------------------------------------


@dataclass
class BinaryRelay(MemoryRelay):
    """MemoryRelay that hands out a `leg` and acks binary frames with the full seq."""

    leg: int | None = 9
    call_id: str = "a-153402-a-b"
    binary: list[bytes] = field(default_factory=list)

    async def send_bytes(self, data: bytes) -> None:
        self.binary.append(data)
        got = frames.decode(data)
        ack = {"type": "ack", "call_id": self.call_id, "seq": got.seq, "delivered": True}
        await self.replies.put({**ack, "t_deliver_ms": rc.epoch_ms()})

    async def send(self, msg: dict[str, Any]) -> None:
        await super().send(msg)
        if msg["type"] == "call_request" and self.leg is not None:
            reply = self.replies.get_nowait()
            await self.replies.put({**reply, "leg": self.leg})


async def test_binary_leg_sends_binary_frames() -> None:
    relay = BinaryRelay()
    r = await rig(relay, send_bytes=relay.send_bytes)
    await until(lambda: r.leg.state == "connected")
    await say(r.leg, speech(1.0), silence(1.0))
    await until(lambda: any(frames.decode(b).kind == "utterance" for b in relay.binary))
    assert relay.of_type("frame") == []  # nothing as JSON
    got = [frames.decode(b) for b in relay.binary]
    assert {f.leg for f in got} == {9}
    assert [f.seq for f in got] == list(range(1, len(got) + 1))
    audio = [f for f in got if f.kind == "audio"]
    assert audio and all(f.tier == 1 for f in audio)
    packet = anlam.decode(next(f.payload for f in got if f.kind == "utterance"))
    assert packet.text == TEXT
    await until(lambda: r.leg.metrics()["tx_frames"] == len(got))
    await r.close()


@pytest.mark.parametrize(("binary", "leg"), [(False, 9), (True, None)])
async def test_json_frames_without_binary_or_leg(binary: bool, leg: int | None) -> None:
    relay = BinaryRelay(leg=leg)
    r = await rig(relay, send_bytes=relay.send_bytes if binary else None)
    await until(lambda: r.leg.state == "connected")
    await say(r.leg, speech(1.0), silence(1.0))
    await until(lambda: len(relay.frames("utterance")) == 1)
    assert relay.binary == [] and relay.frames("audio")
    await r.close()


# --- seal (contract 8.4, G11 #113) ---------------------------------------------------------------

MASTER = bytes(range(32))
PAIR = "a-153402-7f3c9a1e"  # pair ids carry a random suffix (#117)


async def test_sealed_json_frames_open_and_count_the_tag(relay: MemoryRelay) -> None:
    r = await rig(relay, pair=PAIR, seal_key=MASTER)
    await until(lambda: r.leg.state == "connected")
    await say(r.leg, speech(1.0), silence(1.0))
    await until(lambda: len(relay.frames("utterance")) == 1)
    opener = LegSeal(MASTER, f"{PAIR}-a-b")
    sent = relay.of_type("frame")
    plain = [
        opener.open(f["seq"], rc.frame_payload(f), tier=f["tier"], kind=f["kind"]) for f in sent
    ]
    sizes = [len(rc.frame_payload(f)) for f in sent]
    assert sizes == [len(p) + TAG_BYTES for p in plain]
    assert OpusDecoder().decode_frame(plain[0])  # a real Opus frame under the seal
    assert anlam.decode(plain[-1]).text == TEXT
    m = r.leg.metrics()
    assert m["tx_bytes"] == sum(sizes)  # the tag is payload
    await r.close()


async def test_sealed_binary_frames_play_through_a_receiver() -> None:
    """Sender and receiver gateways with the same key: every binary frame opens on the far side."""
    relay = BinaryRelay(call_id=f"{PAIR}-a-b")
    r = await rig(relay, pair=PAIR, seal_key=MASTER, send_bytes=relay.send_bytes)
    await until(lambda: r.leg.state == "connected")
    await say(r.leg, speech(1.0), silence(1.0))
    await until(lambda: any(frames.decode(b).kind == "utterance" for b in relay.binary))
    await r.close()
    sent = len(relay.binary)
    for key, taken in ((MASTER, sent), (bytes(32), 0)):  # same key, then a different one
        rx = Receiver(FakePhone(b""), call_id=f"{PAIR}-a-b", seal_key=key)
        for data in relay.binary:
            await rx.handle_binary(data)
        assert (rx.frames_in, rx.unopened) == (taken, sent - taken)
        await rx.close()


# --- Mimi off the event loop (#118) -------------------------------------------------------------

MIMI_DELAY_S = 0.05  # a slow Mimi: without a thread every call stalls the loop this long


class SlowMimi(FakeMimi):
    """Takes `MIMI_DELAY_S` a call and notes which thread ran it."""

    made: ClassVar[list[SlowMimi]] = []

    def __init__(self, model: Any) -> None:
        super().__init__(model)
        self.threads: set[int] = set()
        SlowMimi.made.append(self)

    def encode_frames(self, pcm: bytes) -> list[bytes]:
        self.threads.add(threading.get_ident())
        time.sleep(MIMI_DELAY_S)
        return super().encode_frames(pcm)


async def test_slow_mimi_does_not_block_the_event_loop(relay: MemoryRelay) -> None:
    relay.full_tiers = (1,)  # the call starts in tier 2
    SlowMimi.made.clear()
    r = await rig(relay, mimi_encoder=SlowMimi)
    await until(lambda: r.leg.state == "connected")
    assert r.leg.tier == 2

    gaps: list[float] = []
    stop = asyncio.Event()

    async def heartbeat() -> None:  # another task on the same loop, e.g. the other leg
        last = time.perf_counter()
        while not stop.is_set():
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    beat = asyncio.create_task(heartbeat())
    await say(r.leg, speech(0.4))
    stop.set()
    await beat
    assert relay.frames("audio") and {f["tier"] for f in relay.frames("audio")} == {2}
    assert max(gaps) < MIMI_DELAY_S * 0.6, f"loop stalled {max(gaps) * 1000:.0f} ms"
    assert SlowMimi.made[0].threads and threading.get_ident() not in SlowMimi.made[0].threads
    await r.close()


async def test_far_hangup_mid_encode_frees_mimi_after_the_thread(relay: MemoryRelay) -> None:
    relay.full_tiers = (1,)
    started, go = threading.Event(), threading.Event()

    class BlockingMimi(FakeMimi):
        def encode_frames(self, pcm: bytes) -> list[bytes]:
            started.set()
            go.wait(2)
            return [b"\x04" + bytes(44)]  # a payload every call: any send after hangup shows

    r = await rig(relay, mimi_encoder=BlockingMimi)
    await until(lambda: r.leg.state == "connected")
    talking = asyncio.create_task(say(r.leg, speech(0.5)))
    await until(started.is_set)
    await r.leg.handle({"type": "hangup", "call_id": r.leg.call_id})
    assert r.leg.state == "ended"
    assert r.pool.in_use == 1  # the thread still runs on the model: not back in the pool yet
    sent = len(relay.frames("audio"))

    go.set()
    await talking
    await until(lambda: r.pool.in_use == 0)
    assert len(relay.frames("audio")) == sent  # nothing left after the hangup
    await r.close()


async def test_sealed_tier2_frames_from_the_mimi_thread_open_in_order(relay: MemoryRelay) -> None:
    relay.full_tiers = (1,)
    SlowMimi.made.clear()
    r = await rig(relay, pair=PAIR, seal_key=MASTER, mimi_encoder=SlowMimi)
    await until(lambda: r.leg.state == "connected")
    await say(r.leg, speech(0.8), silence(0.6))
    audio = relay.frames("audio")
    assert audio and {f["tier"] for f in audio} == {2}
    assert threading.get_ident() not in SlowMimi.made[0].threads
    seqs = [f["seq"] for f in audio]
    assert seqs == sorted(seqs)
    opener = LegSeal(MASTER, f"{PAIR}-a-b")
    for f in audio:  # sealed on the loop after the thread, with the frame's own seq
        assert opener.open(f["seq"], rc.frame_payload(f), tier=2, kind="audio") == b"\x04" + bytes(
            44
        )
    await r.close()


async def test_cancelled_push_mid_encode_does_not_run_two_mimi_threads(relay: MemoryRelay) -> None:
    relay.full_tiers = (1,)
    started, go = threading.Event(), threading.Event()
    active, peak = [0], [0]
    guard = threading.Lock()

    class CountingMimi(FakeMimi):
        def encode_frames(self, pcm: bytes) -> list[bytes]:
            with guard:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            started.set()
            go.wait(2)
            time.sleep(0.02)  # a second thread on the same encoder would overlap here
            with guard:
                active[0] -= 1
            return super().encode_frames(pcm)

    r = await rig(relay, mimi_encoder=CountingMimi)
    await until(lambda: r.leg.state == "connected")
    talking = asyncio.create_task(say(r.leg, speech(0.5)))
    await until(started.is_set)
    talking.cancel()  # e.g. the phone task cancelled at shutdown: the thread keeps running
    with pytest.raises(asyncio.CancelledError):
        await talking
    closing = asyncio.create_task(r.leg.close())  # flushes the partial frame through Mimi
    await asyncio.sleep(0.05)
    go.set()
    await closing
    await until(lambda: r.pool.in_use == 0)
    assert peak[0] == 1  # one encoder state, one thread at a time
    await r.close()


async def test_failed_encode_after_far_hangup_still_frees_mimi(relay: MemoryRelay) -> None:
    relay.full_tiers = (1,)
    started, go = threading.Event(), threading.Event()

    class FailingMimi(FakeMimi):
        def encode_frames(self, pcm: bytes) -> list[bytes]:
            started.set()
            go.wait(2)
            raise RuntimeError("encoder broke")

    r = await rig(relay, mimi_encoder=FailingMimi)
    await until(lambda: r.leg.state == "connected")
    talking = asyncio.create_task(say(r.leg, speech(0.5)))
    await until(started.is_set)
    await r.leg.handle({"type": "hangup", "call_id": r.leg.call_id})
    assert r.pool.in_use == 1
    go.set()
    await asyncio.gather(talking, return_exceptions=True)
    await until(lambda: r.pool.in_use == 0)
    assert r.relay.frames("audio") == []
    await r.close()


async def test_back_down_to_3_during_the_up_wait_cuts_nothing_more(relay: MemoryRelay) -> None:
    # Up from 3 and down again before the first pause: the utterance stays read, and the
    # pending up cut must not split it once more at its next word gap.
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")
    await tier(r.leg, 2)
    await tier(r.leg, 3)
    await say(r.leg, speech(0.8))
    await tier(r.leg, 2)  # waits up to UP_WAIT_S for a pause
    await say(r.leg, speech(0.1))
    await tier(r.leg, 3)  # back down before that pause
    await say(r.leg, speech(0.6), silence(0.04), speech(1.0), silence(1.0))
    await until(lambda: len(relay.frames("utterance")) >= 1)
    await asyncio.sleep(0.2)
    assert [f["tier"] for f in relay.frames("utterance")] == [3]
    assert relay.frames("audio") == []
    await r.close()


# --- tier 1's wide rate (contract 8.4, #155) -----------------------------------------------------


def opus_rate(leg: SenderLeg) -> int | None:
    encoder = leg._encoders.get(1)  # pyright: ignore[reportPrivateUsage]
    return encoder.bitrate if isinstance(encoder, (OpusEncoder, TwoRateOpus)) else None


def mean_payload(frames: list[dict[str, Any]]) -> float:
    return sum(len(rc.frame_payload(f)) for f in frames) / len(frames)


async def test_tier1_starts_wide_and_narrows_at_once_inside_speech(relay: MemoryRelay) -> None:
    r = await rig(relay, opus_wide_bps=WIDE_BITRATE)
    await until(lambda: r.leg.state == "connected")
    assert r.leg.metrics()["opus_kbps"] == 16
    await say(r.leg, speech(0.6))  # still talking
    wide = list(relay.frames("audio"))
    relay.drop = True
    await say(r.leg, speech(0.6))  # still talking: the floor starts at the next frame (#170)
    await until(lambda: opus_rate(r.leg) == BITRATE)
    assert r.leg._segmenter.speaking  # pyright: ignore[reportPrivateUsage]
    assert r.leg.tier == 1 and relay.of_type("tier_change") == []
    assert r.leg.metrics()["opus_kbps"] == 6
    sent = len(relay.frames("audio"))
    await say(r.leg, speech(0.6), silence(1.0))
    floor = relay.frames("audio")[sent:]
    assert floor and mean_payload(floor) < 0.6 * mean_payload(wide)
    assert {f["tier"] for f in wide + floor} == {1}  # the rate is not signalled

    await say(r.leg, speech(0.6))  # the floor is bad too: now tier 2
    await until(lambda: r.leg.tier == 2)
    assert [c["tier"] for c in relay.of_type("tier_change")] == [2]
    assert r.leg.metrics()["opus_kbps"] is None
    await r.close()


async def test_a_widening_waits_for_a_pause(relay: MemoryRelay) -> None:
    # Busy: speech pushed faster than the phone fills a 2 s window only partly (#184).
    cfg = dataclasses.replace(QUICK, wide_hold_ms=300, busy_kbps=1.0, wide_busy_ms=0)
    r = await rig(relay, opus_wide_bps=WIDE_BITRATE, select=cfg)
    await until(lambda: r.leg.state == "connected")
    relay.drop = True
    await say(r.leg, speech(0.6))
    await until(lambda: opus_rate(r.leg) == BITRATE)
    relay.drop = False

    async def talk() -> None:  # one utterance that does not pause
        for _ in range(8):
            await say(r.leg, speech(0.2))
            await asyncio.sleep(0.05)

    talker = asyncio.create_task(talk())
    await until(lambda: r.leg._selector.wide)  # pyright: ignore[reportPrivateUsage]
    assert opus_rate(r.leg) == BITRATE  # good again, but the wide rate waits for the pause
    await talker
    await say(r.leg, silence(1.0))
    await until(lambda: opus_rate(r.leg) == WIDE_BITRATE)
    assert r.leg.tier == 1
    await r.close()


async def test_up_from_tier2_lands_on_the_floor_then_widens(relay: MemoryRelay) -> None:
    cfg = SelectConfig(settle_ms=0, min_frames=3, tail_lost_bad=3, up_hold_ms=300, wide_hold_ms=300,
                       busy_kbps=1.0, wide_busy_ms=0)  # fmt: skip
    r = await rig(relay, opus_wide_bps=WIDE_BITRATE, select=cfg)
    await until(lambda: r.leg.state == "connected")
    relay.drop = True
    await say(r.leg, speech(0.6), silence(1.0))
    await until(lambda: opus_rate(r.leg) == BITRATE)
    await say(r.leg, speech(0.6), silence(1.0))
    await until(lambda: r.leg.tier == 2)
    relay.drop = False
    await until(lambda: r.leg.tier == 1)
    assert opus_rate(r.leg) == BITRATE  # back at the floor, as admission reserved
    await asyncio.sleep(1.0)  # silent: no proof that the link carries the wide rate (#184)
    assert opus_rate(r.leg) == BITRATE and not r.leg._selector.wide  # pyright: ignore[reportPrivateUsage]
    await say(r.leg, speech(0.6), silence(1.0))  # the floor carries speech: widen at the pause
    await until(lambda: opus_rate(r.leg) == WIDE_BITRATE)
    assert [c["tier"] for c in relay.of_type("tier_change")][:2] == [2, 1]
    await r.close()


async def test_kadem_off_keeps_tier1_at_the_floor(relay: MemoryRelay) -> None:
    r = await rig(relay, kadem=False, opus_wide_bps=WIDE_BITRATE)
    await until(lambda: r.leg.state == "connected")
    assert opus_rate(r.leg) == BITRATE and r.leg.metrics()["opus_kbps"] == 6
    await r.close()


async def test_wide_rate_6_keeps_one_floor_encoder_and_no_wide_step(relay: MemoryRelay) -> None:
    # `--opus-wide-kbps 6` turns the wide rate off (#170): main's tier 1, one 6 kbps encoder.
    r = await rig(relay, opus_wide_bps=BITRATE)
    await until(lambda: r.leg.state == "connected")
    await say(r.leg, speech(0.6), silence(0.5))
    encoder = r.leg._encoders.get(1)  # pyright: ignore[reportPrivateUsage]
    assert type(encoder) is OpusEncoder and encoder.bitrate == BITRATE
    assert not r.leg._selector.wide_step  # pyright: ignore[reportPrivateUsage]
    assert r.leg.metrics()["opus_kbps"] == 6
    await r.close()


# --- tier 2's codebook step (contract 8.4, #174) ---------------------------------------------


@dataclass
class RateRelay(MemoryRelay):
    """Acks frames as a FIFO link of `kbps` would deliver them (relay clock); a step down drops
    the queued audio (contract 4.2)."""

    kbps: float = 3.0
    free_ms: float = 0.0  # when the link is free again

    async def send(self, msg: dict[str, Any]) -> None:
        if msg["type"] == "tier_change":
            self.free_ms = min(self.free_ms, float(rc.epoch_ms()))
        if msg["type"] != "frame":
            await super().send(msg)
            return
        self.received.append(msg)
        start = max(float(msg["t_send_ms"]), self.free_ms)
        self.free_ms = start + len(rc.frame_payload(msg)) * 8 / self.kbps
        ack = {"type": "ack", "call_id": msg["call_id"], "seq": msg["seq"], "delivered": True}
        await self.replies.put({**ack, "t_deliver_ms": round(self.free_ms) + 20})


async def say_live(leg: SenderLeg, seconds: float) -> None:
    """Speech pushed at the phone's pace, so the link's queue builds as it would."""
    pcm = speech(seconds).tobytes()
    for i in range(0, len(pcm), FRAME_BYTES):
        await leg.push(pcm[i : i + FRAME_BYTES])
        await asyncio.sleep(PHONE_FRAME_S)


def mimi_k(leg: SenderLeg) -> int | None:
    return leg.metrics()["mimi_k"]


def sizes(frames: list[dict[str, Any]]) -> list[int]:
    return [len(rc.frame_payload(f)) for f in frames if f["tier"] == 2]


async def test_tier2_starts_wide_on_a_link_that_carried_it_and_narrows_inside_speech() -> None:
    relay = RateRelay(kbps=3.0)
    r = await rig(relay, mimi_wide_k=WIDE_CODEBOOKS)
    await until(lambda: r.leg.state == "connected")
    assert mimi_k(r.leg) is None  # outside tier 2

    async def talk() -> None:  # one utterance that never pauses
        while r.leg.tier == 1:  # 6.4 kbps on a 3 kbps link: a queue, then tier 2
            await say_live(r.leg, 0.2)
        assert mimi_k(r.leg) == WIDE_CODEBOOKS  # tier 1's last measurement: ~3 kbps carried
        await say_live(r.leg, 1.0)
        assert set(sizes(relay.frames("audio"))) == {payload_size(4, WIDE_CODEBOOKS)}
        relay.kbps = 1.6  # now 16 codebooks (2.2 kbps) do not fit, 8 (1.1) do
        while mimi_k(r.leg) == WIDE_CODEBOOKS and r.leg.tier == 2:
            await say_live(r.leg, 0.2)
        await say_live(r.leg, 0.7)

    await asyncio.wait_for(talk(), timeout=15)
    assert r.leg._segmenter.speaking  # pyright: ignore[reportPrivateUsage]
    assert r.leg.tier == 2 and mimi_k(r.leg) == NUM_CODEBOOKS
    assert sizes(relay.frames("audio"))[-1] == payload_size(4, NUM_CODEBOOKS)  # inside speech
    assert [c["tier"] for c in relay.of_type("tier_change")] == [2]
    await r.close()


async def test_tier2_floor_widens_only_in_a_pause() -> None:
    relay = MemoryRelay(refuse_tiers=(1,))  # tier 1 never fits again
    cfg = dataclasses.replace(QUICK, up_hold_ms=300, wide_hold_ms=300)
    r = await rig(relay, mimi_wide_k=WIDE_CODEBOOKS, select=cfg)
    await until(lambda: r.leg.state == "connected")
    relay.drop = True  # no deliveries: tier 2 starts on its floor
    await say(r.leg, speech(0.6))
    await until(lambda: r.leg.tier == 2)
    assert mimi_k(r.leg) == NUM_CODEBOOKS
    relay.drop = False
    sent = len(relay.frames("audio"))

    async def talk() -> None:
        while not r.leg._selector.wide:  # pyright: ignore[reportPrivateUsage]
            await say(r.leg, speech(0.2))
            await asyncio.sleep(0.02)
        for _ in range(4):  # still speaking: the widening waits
            await say(r.leg, speech(0.2))
            assert mimi_k(r.leg) == NUM_CODEBOOKS

    await asyncio.wait_for(talk(), timeout=10)
    await say(r.leg, speech(0.2), silence(1.0))  # the utterance ends: 16 codebooks from here
    await until(lambda: mimi_k(r.leg) == WIDE_CODEBOOKS)
    assert set(sizes(relay.frames("audio")[sent:])) == {payload_size(4, NUM_CODEBOOKS)}
    sent = len(relay.frames("audio"))
    await say(r.leg, speech(0.8), silence(1.0))
    assert set(sizes(relay.frames("audio")[sent:])) == {payload_size(4, WIDE_CODEBOOKS)}
    assert r.leg.tier == 2 and relay.of_type("tier_change")[0]["tier"] == 2
    await r.close()


async def test_the_codebook_step_is_off_at_8_and_with_kadem_off(relay: MemoryRelay) -> None:
    with pytest.raises(ValueError):
        await rig(relay, mimi_wide_k=WIDE_CODEBOOKS + 1)
    r = await rig(relay, mimi_wide_k=NUM_CODEBOOKS, kadem=False)
    assert r.leg._wide_k is None  # pyright: ignore[reportPrivateUsage]
    await r.close()


async def test_tier2_stays_at_8_codebooks_by_default() -> None:
    # #174: the codebook step is off unless asked for, so tier 2 is what main sent.
    assert inspect.signature(SenderLeg).parameters["mimi_wide_k"].default == NUM_CODEBOOKS
    relay = RateRelay(kbps=3.0)  # the link that starts tier 2 wide when the step is on
    r = await rig(relay)
    await until(lambda: r.leg.state == "connected")

    async def talk() -> None:
        while r.leg.tier == 1:
            await say_live(r.leg, 0.2)
        await say_live(r.leg, 1.0)

    await asyncio.wait_for(talk(), timeout=15)
    assert r.leg._selector.mimi_wide_kbps is None  # pyright: ignore[reportPrivateUsage]
    assert mimi_k(r.leg) == NUM_CODEBOOKS
    assert set(sizes(relay.frames("audio"))) == {payload_size(4, NUM_CODEBOOKS)}
    await r.close()
