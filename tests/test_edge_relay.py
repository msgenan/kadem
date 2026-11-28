"""Edge against a fake relay: hello/welcome, call accept/busy, tier-1 frames, acks, hangup."""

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

from kadem.codecs.opus import SAMPLE_RATE, OpusDecoder, OpusEncoder
from kadem.edge import relay_client as rc
from kadem.edge.app import FRAME_PCM_BYTES, CallState, EdgeSession, create_app


@dataclass
class FakeRelay:
    busy: str | None = None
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
                reply = (
                    {"type": "call_busy", "reason": self.busy}
                    if self.busy
                    else {"type": "call_accepted"}
                )
                await ws.send(json.dumps({**reply, "call_id": msg["call_id"], "tier": msg["tier"]}))
            elif msg["type"] == "frame":
                ack = {"type": "ack", "call_id": msg["call_id"], "seq": msg["seq"]}
                await ws.send(json.dumps({**ack, "delivered": True, "t_deliver_ms": 0}))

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
