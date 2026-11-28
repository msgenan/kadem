"""Edge against a fake relay: calls, busy, tier frames, acks, hangup, intro and utterance."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from websockets.asyncio.server import ServerConnection, serve

from kadem.codecs import anlam
from kadem.codecs.anlam import Location
from kadem.codecs.neural import PAYLOAD_BYTES_PCM
from kadem.codecs.opus import SAMPLE_RATE, OpusDecoder, OpusEncoder
from kadem.codecs.stt import Transcriber, Transcript, Word
from kadem.edge import meaning
from kadem.edge import relay_client as rc
from kadem.edge.app import FRAME_PCM_BYTES, CallState, EdgeSession, create_app, default_encoder
from kadem.edge.meaning import TextChannel, intro_packet, utterance_fields
from kadem.edge.tier_select import SelectConfig


@dataclass
class FakeRelay:
    busy: str | None = None
    full_tiers: tuple[int, ...] = ()  # call_busy no_capacity for these tiers only
    tier_busy: str | None = None
    drop: bool = False  # ack every frame as dropped
    ack_delay: float = 0.0  # like the real relay, which acks after latency + queue wait
    acked: int = 0
    acked_at_hangup: int | None = None
    received: list[dict[str, Any]] = field(default_factory=list)
    url: str = ""
    conn: ServerConnection | None = None

    async def handler(self, ws: ServerConnection) -> None:
        self.conn = ws
        hello = json.loads(await ws.recv())
        await ws.send(json.dumps({"type": "welcome", "peer": hello["peer"], "link": hello["link"]}))
        async for raw in ws:
            msg = json.loads(raw)
            self.received.append(msg)
            if msg["type"] == "call_request":
                busy = self.busy or ("no_capacity" if msg["tier"] in self.full_tiers else None)
                reply = {"type": "call_busy", "reason": busy} if busy else {"type": "call_accepted"}
                await ws.send(json.dumps({**reply, "call_id": msg["call_id"], "tier": msg["tier"]}))
            elif msg["type"] == "tier_change":
                reply = (
                    {"type": "tier_busy", "reason": self.tier_busy}
                    if self.tier_busy
                    else {"type": "tier_accepted"}
                )
                await ws.send(json.dumps({**reply, "call_id": msg["call_id"], "tier": msg["tier"]}))
            elif msg["type"] == "frame":
                ack = {"type": "ack", "call_id": msg["call_id"], "seq": msg["seq"]}
                ack |= {"delivered": not self.drop, "t_deliver_ms": msg["t_send_ms"] + 90}
                if self.ack_delay:
                    asyncio.get_running_loop().call_later(
                        self.ack_delay, lambda a=ack: asyncio.ensure_future(self._ack(ws, a))
                    )
                else:
                    await self._ack(ws, ack)
            elif msg["type"] == "hangup":
                self.acked_at_hangup = self.acked

    async def _ack(self, ws: ServerConnection, ack: dict[str, Any]) -> None:
        self.acked += 1
        await ws.send(json.dumps(ack))

    def of_type(self, kind: str) -> list[dict[str, Any]]:
        return [m for m in self.received if m["type"] == kind]


@pytest.fixture
async def relay() -> AsyncIterator[FakeRelay]:
    fake = FakeRelay()
    async with serve(fake.handler, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        fake.url = f"ws://127.0.0.1:{port}"
        yield fake


class Browser:
    """Collects what the edge sends to the page."""

    def __init__(self) -> None:
        self.statuses: list[dict[str, Any]] = []
        self.audio: list[bytes] = []

    async def send_json(self, msg: dict[str, Any]) -> None:
        self.statuses.append(msg)

    async def send_bytes(self, data: bytes) -> None:
        self.audio.append(data)

    @property
    def last(self) -> dict[str, Any]:
        return self.statuses[-1]


async def until(cond: Any, timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


def tone(seconds: float) -> bytes:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return (8000 * np.sin(2 * np.pi * 300 * t)).astype(np.int16).tobytes()


def test_builders_follow_contract() -> None:
    assert rc.peer_endpoint("ws://h:8800/") == "ws://h:8800/ws/peer"
    assert rc.peer_endpoint("ws://h:8800/ws/peer") == "ws://h:8800/ws/peer"
    req = rc.call_request("mac-1", 1, True, True, "mac", "Canlı arayan")
    assert req == {
        "type": "call_request",
        "call_id": "mac-1",
        "to": "112",
        "tier": 1,
        "kadem": True,
        "live": True,
        "caller": {"id": "mac", "label": "Canlı arayan"},
    }
    f = rc.frame("mac-1", 17, 1, "audio", b"\x01\x02", t_send_ms=5)
    assert f["payload_b64"] == "AQI=" and f["seq"] == 17 and f["t_send_ms"] == 5
    assert rc.frame_payload(f) == b"\x01\x02"


def test_call_state_ignores_other_calls() -> None:
    call = CallState()
    call.start("mac-1", kadem=False)
    assert not call.on_relay({"type": "call_accepted", "call_id": "mac-2", "tier": 1})
    assert call.on_relay({"type": "call_accepted", "call_id": "mac-1", "tier": 1})
    assert call.state == "connected"
    call.on_relay({"type": "ack", "call_id": "mac-1", "delivered": False})
    assert call.dropped == 1


async def test_call_ptt_sends_tier1_frames(relay: FakeRelay) -> None:
    page = Browser()
    edge = EdgeSession(page.send_json, page.send_bytes, relay.url, peer="mac")
    assert await edge.connect_relay()
    assert page.last["relay"] is True

    await edge.handle_text({"type": "call", "kadem": False})
    await until(lambda: page.last["state"] == "connected")
    (req,) = relay.of_type("call_request")
    assert req["tier"] == 1 and req["kadem"] is False and req["live"] is True and req["to"] == "112"

    await edge.handle_pcm(tone(0.1))  # PTT not pressed: dropped
    await edge.handle_text({"type": "ptt", "down": True})
    pcm = tone(1.0)
    for i in range(0, len(pcm), 960):  # 20 ms chunks, as the browser sends them
        await edge.handle_pcm(pcm[i : i + 960])
    await edge.handle_text({"type": "ptt", "down": False})

    expected = -(-len(pcm) // FRAME_PCM_BYTES)  # the last partial frame is padded, not lost
    await until(lambda: page.last["delivered"] == expected)
    frames = relay.of_type("frame")
    assert len(frames) == expected
    assert [f["seq"] for f in frames] == list(range(1, expected + 1))
    assert all(f["tier"] == 1 and f["kind"] == "audio" for f in frames)
    payloads = [rc.frame_payload(f) for f in frames]
    assert page.last["bytes_sent"] == sum(len(p) for p in payloads)

    decoder = OpusDecoder()
    out = b"".join(decoder.decode_frame(p) for p in payloads)
    assert abs(len(out) - expected * FRAME_PCM_BYTES) <= FRAME_PCM_BYTES

    await edge.handle_text({"type": "hangup"})
    await until(lambda: bool(relay.of_type("hangup")))
    assert page.last["state"] == "ended"
    await edge.close()


async def test_busy_is_shown(relay: FakeRelay) -> None:
    relay.busy = "no_capacity"
    page = Browser()
    edge = EdgeSession(page.send_json, page.send_bytes, relay.url)
    await edge.handle_text({"type": "call", "kadem": False})
    await until(lambda: page.last["state"] == "busy")
    assert page.last["reason"] == "no_capacity"
    await edge.handle_text({"type": "ptt", "down": True})
    assert not page.last["ptt"]
    await edge.close()


async def test_remote_hangup_and_relay_loss(relay: FakeRelay) -> None:
    page = Browser()
    edge = EdgeSession(page.send_json, page.send_bytes, relay.url)
    await edge.handle_text({"type": "call", "kadem": True})
    await until(lambda: page.last["state"] == "connected")
    assert relay.conn is not None
    await relay.conn.send(json.dumps({"type": "hangup", "call_id": page.last["call_id"]}))
    await until(lambda: page.last["state"] == "ended")

    await edge.handle_text({"type": "call", "kadem": True})
    await until(lambda: page.last["state"] == "connected")
    await relay.conn.close()
    await until(lambda: page.last["state"] == "error")
    assert page.last["relay"] is False and page.last["reason"] == "relay_closed"
    await edge.close()


async def test_callee_audio_is_played_and_bad_frames_are_skipped(relay: FakeRelay) -> None:
    page = Browser()
    edge = EdgeSession(page.send_json, page.send_bytes, relay.url)
    await edge.handle_text({"type": "call", "kadem": False})
    await until(lambda: page.last["state"] == "connected")
    call_id = page.last["call_id"]
    conn = relay.conn
    assert conn is not None

    async def from_callee(payload_b64: str, call: str = call_id, tier: int = 1) -> None:
        msg = {"type": "frame", "call_id": call, "seq": 1, "tier": tier, "kind": "audio"}
        await conn.send(json.dumps({**msg, "t_send_ms": 0, "payload_b64": payload_b64}))

    await from_callee("not base64!")  # bad base64
    await from_callee(base64.b64encode(b"\x05ab").decode())  # truncated frame
    await from_callee(base64.b64encode(b"\x03\xff\xff\xff\x01\x00").decode())  # not Opus
    encoder = OpusEncoder()
    (good,) = encoder.encode_frames(tone(0.06))
    good_b64 = base64.b64encode(good).decode()
    await from_callee(good_b64, call="other-call")  # another call: ignored
    await from_callee(good_b64, tier=2)  # not tier 1: ignored
    await from_callee(good_b64)
    await until(lambda: bool(page.audio))
    assert len(page.audio) == 1 and abs(len(page.audio[0]) - FRAME_PCM_BYTES) <= 64
    assert page.last["state"] == "connected"
    await edge.close()


def test_browser_garbage_keeps_the_socket_open() -> None:
    client = TestClient(create_app(relay_url="ws://127.0.0.1:9"))
    with client.websocket_connect("/ws/caller") as ws:
        assert ws.receive_json()["state"] == "error"  # relay unreachable at connect
        ws.send_text("not json")
        ws.send_text("[1, 2]")
        ws.send_json({"type": "nope"})
        ws.send_bytes(b"\x00" * 960)  # PCM outside a call is dropped
        ws.send_json({"type": "call", "kadem": False})
        status = ws.receive_json()
        assert status["state"] == "error" and status["relay"] is False


async def test_unreachable_relay_is_an_error() -> None:
    page = Browser()
    edge = EdgeSession(page.send_json, page.send_bytes, "ws://127.0.0.1:9")
    await edge.handle_text({"type": "call", "kadem": False})
    assert page.last["state"] == "error" and page.last["relay"] is False


def test_page_and_worklet_are_served() -> None:
    client = TestClient(create_app(relay_url="ws://127.0.0.1:9"))
    page = client.get("/")
    assert page.status_code == 200 and "Bas-konuş" in page.text
    worklet = client.get("/static/audio-worklet.js")
    assert worklet.status_code == 200 and "kadem-capture" in worklet.text


# --- text side channel (contract 3 and 5): intro, utterance, tier picking, tier 3 ----------

TEXT = "Atatürk Caddesi 14 numarada bina çöktü, 3 kişi enkaz altında, yardım edin."
HERE = Location(lat_e5=4098100, lon_e5=2872150)


class FakeWhisper:
    def __init__(self, text: str = TEXT) -> None:
        self.text = text
        self.calls = 0

    def transcribe(self, audio16k: np.ndarray) -> tuple[str, list[Word]]:
        self.calls += 1
        return self.text, []


class FakeMimi:
    """Stands in for the tier-2 encoder: one 45-byte payload per 320 ms of PCM."""

    def __init__(self) -> None:
        self.buf = 0

    def encode_frames(self, pcm: bytes) -> list[bytes]:
        self.buf += len(pcm)
        n, self.buf = divmod(self.buf, PAYLOAD_BYTES_PCM)
        return [b"\x04" + bytes(44)] * n


def encoders(tier: int):
    return FakeMimi() if tier == 2 else default_encoder(tier)


def session(relay: FakeRelay, whisper: FakeWhisper | None = None) -> tuple[Browser, EdgeSession]:
    page = Browser()
    text = TextChannel(Transcriber(backend=whisper or FakeWhisper()))
    edge = EdgeSession(
        page.send_json, page.send_bytes, relay.url, text=text, make_encoder=encoders, location=HERE
    )
    return page, edge


async def speak(edge: EdgeSession, seconds: float = 1.0) -> None:
    await edge.handle_text({"type": "ptt", "down": True})
    pcm = tone(seconds)
    for i in range(0, len(pcm), 960):
        await edge.handle_pcm(pcm[i : i + 960])
    await edge.handle_text({"type": "ptt", "down": False})


def frames(relay: FakeRelay, kind: str) -> list[dict]:
    return [f for f in relay.of_type("frame") if f["kind"] == kind]


async def until_utterances(page: Browser, relay: FakeRelay, n: int) -> None:
    """Wait until the page counts n utterances and the relay has read them too.

    The edge counts a frame once it is written to the socket, so the page can be ahead of the
    fake relay; the socket keeps order, so every frame sent before the utterance is in by then.
    """
    await until(lambda: page.last["utterances"] == n and len(frames(relay, "utterance")) == n)


# --- pure packet builders --------------------------------------------------------------------


def test_intro_has_location_and_unknown_counts_only() -> None:
    out = anlam.decode(intro_packet(HERE))
    assert out.location == HERE
    assert out.counts == anlam.Counts()  # nothing said yet: every count unknown
    assert out.prosody is None and out.text is None


def test_utterance_fields_fill_every_section() -> None:
    audio = (np.sin(np.arange(24_000) / 24_000 * 2 * np.pi * 200) * 0.3).astype(np.float32)
    fields = utterance_fields(Transcript(TEXT, (), audio), HERE)
    payload = anlam.encode(fields)
    out = anlam.decode(payload)
    assert out.location == HERE and out.text == TEXT
    assert out.counts is not None and out.counts.trapped == 3
    assert out.prosody is not None and len(out.prosody.emphasis) == len(TEXT.split())
    assert len(payload) <= 200  # contract 5 target


def test_caller_location_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KADEM_CALLER_LAT", raising=False)
    monkeypatch.delenv("KADEM_CALLER_LON", raising=False)
    assert meaning.caller_location() == Location(4098100, 2872150)
    monkeypatch.setenv("KADEM_CALLER_LAT", "40.97918")
    monkeypatch.setenv("KADEM_CALLER_LON", "28.7256")
    assert meaning.caller_location() == Location(4097918, 2872560)


async def test_text_channel_drops_silence_and_model_errors() -> None:
    whisper = FakeWhisper()
    channel = TextChannel(Transcriber(backend=whisper))
    assert await channel.utterance(bytes(48_000), HERE) is None  # silence never reaches Whisper
    assert whisper.calls == 0

    class Broken:
        def transcribe(self, audio16k: np.ndarray) -> tuple[str, list[Word]]:
            raise RuntimeError("model gone")

    assert await TextChannel(Transcriber(backend=Broken())).utterance(tone(1.0), HERE) is None


# --- edge session ----------------------------------------------------------------------------


async def test_tier3_call_sends_intro_and_utterance_but_no_audio(relay: FakeRelay) -> None:
    page, edge = session(relay)
    await edge.handle_text({"type": "tier", "tier": 3})
    assert page.last["pick"] == 3
    await edge.handle_text({"type": "call", "kadem": True})
    await until(
        lambda: (
            page.last["last_kind"] == "intro"
            and relay.of_type("call_request")
            and frames(relay, "intro")
        )
    )
    (req,) = relay.of_type("call_request")
    assert req["tier"] == 3 and req["kadem"] is True
    (intro,) = frames(relay, "intro")
    assert intro["tier"] == 3 and anlam.decode(rc.frame_payload(intro)).location == HERE

    await speak(edge)
    await until_utterances(page, relay, 1)
    assert not frames(relay, "audio")  # tier 3: the phone sends no audio at all
    (utt,) = frames(relay, "utterance")
    payload = rc.frame_payload(utt)
    assert anlam.decode(payload).text == TEXT
    assert page.last["last_bytes"] == len(payload) and page.last["last_text"] == TEXT
    assert page.last["text_bytes"] == len(payload) + len(rc.frame_payload(intro))
    assert page.last["bytes_sent"] == page.last["text_bytes"]
    assert [f["seq"] for f in relay.of_type("frame")] == [1, 2]
    await edge.close()


async def test_tier1_kadem_on_sends_text_beside_the_audio(relay: FakeRelay) -> None:
    page, edge = session(relay)
    await edge.handle_text({"type": "call", "kadem": True})
    await until(lambda: page.last["last_kind"] == "intro")
    await speak(edge)
    await until_utterances(page, relay, 1)
    assert frames(relay, "audio") and all(f["tier"] == 1 for f in frames(relay, "audio"))
    assert frames(relay, "utterance")[0]["seq"] > frames(relay, "audio")[-1]["seq"]
    await edge.close()


async def test_kadem_off_sends_no_text_and_ignores_the_pick(relay: FakeRelay) -> None:
    whisper = FakeWhisper()
    page, edge = session(relay, whisper)
    await edge.handle_text({"type": "tier", "tier": 3})
    await edge.handle_text({"type": "call", "kadem": False})
    await until(lambda: page.last["state"] == "connected")
    assert relay.of_type("call_request")[0]["tier"] == 1
    await speak(edge)
    await until(lambda: page.last["delivered"] == len(relay.of_type("frame")) > 0)
    assert {f["kind"] for f in relay.of_type("frame")} == {"audio"}
    assert whisper.calls == 0
    await edge.close()


async def test_tier_change_during_the_call(relay: FakeRelay) -> None:
    page, edge = session(relay)
    await edge.handle_text({"type": "call", "kadem": True})
    await until(lambda: page.last["state"] == "connected")
    await edge.handle_text({"type": "tier", "tier": 2})
    await until(lambda: page.last["tier"] == 2)
    (change,) = relay.of_type("tier_change")
    assert change["tier"] == 2
    await speak(edge, 1.0)
    await until_utterances(page, relay, 1)
    audio = frames(relay, "audio")
    assert len(audio) == 4 and all(f["tier"] == 2 for f in audio)  # 1 s padded to 4 × 320 ms

    await edge.handle_text({"type": "tier", "tier": 3})
    await until(lambda: page.last["tier"] == 3)
    await speak(edge, 0.5)
    await until_utterances(page, relay, 2)
    assert len(frames(relay, "audio")) == 4  # nothing more after tier 3

    relay.tier_busy = "no_capacity"
    await edge.handle_text({"type": "tier", "tier": 1})
    await until(lambda: page.last["note"] == "tier_busy:no_capacity")
    assert page.last["tier"] == 3 and page.last["pick"] == 3
    await edge.close()


async def test_missing_tier2_codec_is_a_note_not_a_crash(relay: FakeRelay) -> None:
    def no_mimi(tier: int):
        if tier == 2:
            raise ImportError("No module named 'torch'")
        return default_encoder(tier)

    page = Browser()
    edge = EdgeSession(page.send_json, page.send_bytes, relay.url, make_encoder=no_mimi)
    await edge.handle_text({"type": "tier", "tier": 2})
    await edge.handle_text({"type": "call", "kadem": True})
    await until(lambda: page.last["state"] == "connected")
    assert relay.of_type("call_request")[0]["tier"] == 1
    assert page.last["note"] == "codec_unavailable:2" and page.last["pick"] == 1
    await edge.close()


async def test_hangup_waits_for_the_last_utterance(relay: FakeRelay) -> None:
    page, edge = session(relay)
    await edge.handle_text({"type": "tier", "tier": 3})
    await edge.handle_text({"type": "call", "kadem": True})
    await until(lambda: page.last["state"] == "connected")
    await edge.handle_text({"type": "ptt", "down": True})
    pcm = tone(1.0)
    for i in range(0, len(pcm), 960):
        await edge.handle_pcm(pcm[i : i + 960])
    await edge.handle_text({"type": "hangup"})  # still holding push-to-talk
    await until(lambda: bool(relay.of_type("hangup")))
    kinds = [m.get("kind", m["type"]) for m in relay.received if m["type"] in ("frame", "hangup")]
    assert kinds == ["intro", "utterance", "hangup"]
    await edge.close()


async def test_hangup_waits_until_the_relay_settled_every_frame(relay: FakeRelay) -> None:
    # The relay ends a call at once on hangup and drops frames still in flight, so a hangup
    # sent right behind the last utterance would lose it (seen with the real relay).
    relay.ack_delay = 0.2
    page, edge = session(relay)
    await edge.handle_text({"type": "tier", "tier": 3})
    await edge.handle_text({"type": "call", "kadem": True})
    await until(lambda: page.last["state"] == "connected")
    await speak(edge)
    await edge.handle_text({"type": "hangup"})
    await until(lambda: relay.acked_at_hangup is not None)
    assert len(frames(relay, "utterance")) == 1
    assert relay.acked_at_hangup == len(relay.of_type("frame")) == 2
    await edge.close()


# --- measurement and automatic tiers (#15) ---------------------------------------------------

QUICK = SelectConfig(settle_ms=0, min_frames=3, tail_lost_bad=3, up_hold_ms=60_000)


def auto_session(relay: FakeRelay) -> tuple[Browser, EdgeSession]:
    page = Browser()
    text = TextChannel(Transcriber(backend=FakeWhisper()))
    edge = EdgeSession(
        page.send_json,
        page.send_bytes,
        relay.url,
        text=text,
        make_encoder=encoders,
        location=HERE,
        select=QUICK,
    )
    return page, edge


async def test_status_carries_the_measurement_and_monitor(relay: FakeRelay) -> None:
    page, edge = auto_session(relay)
    await edge.handle_text({"type": "call", "kadem": False})
    await until(lambda: page.last["state"] == "connected")
    await speak(edge, 0.6)
    await until(lambda: page.last["meas"].get("delivered", 0) >= 10)
    meas = page.last["meas"]
    # t_deliver - t_send is always 90 here: over the call's lowest that is no queue at all
    assert meas["delay_ms"] == 0 and meas["loss_pct"] == 0
    assert page.last["monitor"] == f"{relay.url}/ws/monitor" and page.last["link"] == "main"
    assert page.last["auto"] is True
    await edge.close()


async def test_bad_link_steps_the_call_down_by_itself(relay: FakeRelay) -> None:
    page, edge = auto_session(relay)
    await edge.handle_text({"type": "call", "kadem": True})
    await until(lambda: page.last["state"] == "connected")
    relay.drop = True
    await speak(edge, 0.6)
    await until(lambda: page.last["tier"] == 2)
    assert relay.of_type("tier_change")[0]["tier"] == 2
    assert page.last["verdict"] == "bad"
    await edge.close()


async def test_kadem_off_or_a_hand_picked_tier_never_moves(relay: FakeRelay) -> None:
    for start in ({"type": "call", "kadem": False}, {"type": "tier", "tier": 1}):
        page, edge = auto_session(relay)
        relay.drop = False
        await edge.handle_text(start)
        if start["type"] == "tier":
            assert page.last["auto"] is False
            await edge.handle_text({"type": "call", "kadem": True})
        await until(lambda p=page: p.last["state"] == "connected")
        relay.drop = True
        await speak(edge, 0.6)
        await until(lambda p=page: p.last.get("verdict") == "bad")
        assert relay.of_type("tier_change") == [] and page.last["tier"] == 1
        await edge.close()
        relay.received.clear()


async def test_refused_tier_goes_one_lower_and_full_line_redials_lower(relay: FakeRelay) -> None:
    relay.full_tiers = (1, 2)
    page, edge = auto_session(relay)
    await edge.handle_text({"type": "call", "kadem": True})
    await until(lambda: page.last["state"] == "connected")
    assert [r["tier"] for r in relay.of_type("call_request")] == [1, 2, 3]
    assert page.last["tier"] == 3 and page.last["reason"] is None
    await edge.close()

    relay.full_tiers, relay.received = (), []
    page, edge = auto_session(relay)
    await edge.handle_text({"type": "call", "kadem": True})
    await until(lambda: page.last["state"] == "connected")
    relay.tier_busy, relay.drop = "no_capacity", True
    await speak(edge, 0.6)
    await until(lambda: len(relay.of_type("tier_change")) >= 2)
    assert [c["tier"] for c in relay.of_type("tier_change")][:2] == [2, 3]
    await edge.close()


def test_hello_without_binary_is_unchanged() -> None:
    # The edge and load generator keep sending the v1 hello byte for byte (contract 4.1).
    assert json.dumps(rc.hello("mac", "main")) == '{"type": "hello", "peer": "mac", "link": "main"}'
    assert rc.hello("gw-a", "a-b", binary=True) == {
        "type": "hello",
        "peer": "gw-a",
        "link": "a-b",
        "binary": True,
    }


async def test_client_binary_only_when_welcome_agrees() -> None:
    hellos: list[dict[str, Any]] = []

    async def handler(ws: ServerConnection) -> None:
        hello = json.loads(await ws.recv())
        hellos.append(hello)
        welcome = {"type": "welcome", "peer": hello["peer"], "link": hello["link"]}
        if hello.get("binary") and hello["peer"] != "gw-old":
            welcome["binary"] = True
        await ws.send(json.dumps(welcome))
        await ws.send(b"\x01\x07rest")  # a binary frame
        await ws.send(json.dumps({"type": "ack", "seq": 1}))
        await ws.wait_closed()

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        url = f"ws://127.0.0.1:{port}"
        plain = await rc.RelayClient.connect(url, "mac")
        old = await rc.RelayClient.connect(url, "gw-old", "a-b", binary=True)
        new = await rc.RelayClient.connect(url, "gw-a", "a-b", binary=True)
        assert (plain.binary, old.binary, new.binary) == (False, False, True)
        assert "binary" not in hellos[0]
        got = []
        async for msg in new.incoming():
            got.append(msg)
            if len(got) == 2:
                break
        assert got == [b"\x01\x07rest", {"type": "ack", "seq": 1}]
        async for msg in plain.messages():  # JSON only: the binary message is skipped
            assert msg == {"type": "ack", "seq": 1}
            break
        for client in (plain, old, new):
            await client.close()
