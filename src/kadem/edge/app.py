"""Caller app (contract sections 2 and 4.1-4.3): browser bridge, push-to-talk, tier 1.

The browser sends PCM s16le mono 24 kHz in 20 ms chunks (binary WebSocket messages)
while push-to-talk is held, plus JSON control messages:

    {"type":"call","kadem":true}     dial 112 (tier 1; tier selection comes with issue #15)
    {"type":"ptt","down":true}       push-to-talk pressed / released
    {"type":"hangup"}

The edge answers with `{"type":"status", ...}` JSON after every change and forwards any audio
the callee sends back as binary PCM in the same format, for playback.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from kadem.codecs.opus import PACKET_BYTES_PCM, PACKETS_PER_FRAME, OpusDecoder, OpusEncoder
from kadem.edge import relay_client as rc

log = logging.getLogger("kadem.edge")

WEB_DIR = Path(__file__).resolve().parents[3] / "web" / "caller"
FRAME_PCM_BYTES = PACKET_BYTES_PCM * PACKETS_PER_FRAME  # 60 ms of PCM per tier-1 frame
LIVE_LABEL = "Canlı arayan"

SendJson = Callable[[dict[str, Any]], Awaitable[None]]
SendBytes = Callable[[bytes], Awaitable[None]]


@dataclass
class CallState:
    """What the caller page shows. `state` is idle | calling | connected | busy | ended | error."""

    state: str = "idle"
    relay: bool = False
    call_id: str | None = None
    tier: int = 1
    kadem: bool = False
    ptt: bool = False
    seq: int = 0
    frames_sent: int = 0
    bytes_sent: int = 0
    delivered: int = 0
    dropped: int = 0
    reason: str | None = None

    def start(self, call_id: str, kadem: bool) -> None:
        self.state, self.call_id, self.kadem, self.tier = "calling", call_id, kadem, 1
        self.ptt = False
        self.seq = self.frames_sent = self.bytes_sent = self.delivered = self.dropped = 0
        self.reason = None

    def next_seq(self) -> int:
        self.seq += 1
        return self.seq

    def count_sent(self, payload: bytes) -> None:
        self.frames_sent += 1
        self.bytes_sent += len(payload)  # contract section 3: payload bytes only

    def on_relay(self, msg: dict[str, Any]) -> bool:
        """Apply one relay message for the current call; return True if the state changed."""
        if msg.get("call_id") != self.call_id or self.call_id is None:
            return False
        kind = msg.get("type")
        if kind == "call_accepted" and self.state == "calling":
            self.state, self.tier = "connected", int(msg.get("tier", self.tier))
        elif kind == "call_busy" and self.state == "calling":
            self.state, self.reason = "busy", msg.get("reason")
        elif kind == "tier_accepted":
            self.tier = int(msg.get("tier", self.tier))
        elif kind == "hangup" and self.state in ("calling", "connected"):
            self.state, self.ptt, self.reason = "ended", False, "remote_hangup"
        elif kind == "ack":
            if msg.get("delivered"):
                self.delivered += 1
            else:
                self.dropped += 1
        else:
            return False
        return True

    def to_message(self) -> dict[str, Any]:
        return {"type": "status", **asdict(self)}


def new_call_id(peer: str) -> str:
    return f"{peer}-{time.strftime('%H%M%S')}"


class EdgeSession:
    """One browser page: its relay peer connection, current call and tier-1 encoder."""

    def __init__(
        self,
        send_json: SendJson,
        send_bytes: SendBytes,
        relay_url: str,
        peer: str = "mac",
        link: str = "main",
    ) -> None:
        self._send_json = send_json
        self._send_bytes = send_bytes
        self._relay_url = relay_url
        self.peer = peer
        self.link = link
        self.call = CallState()
        self._client: rc.RelayClient | None = None
        self._reader: asyncio.Task[None] | None = None
        self._encoder: OpusEncoder | None = None
        self._decoder: OpusDecoder | None = None
        self._pending_pcm = 0  # PCM bytes fed to the encoder that have not left as a frame yet

    async def push_status(self) -> None:
        await self._send_json(self.call.to_message())

    async def connect_relay(self) -> bool:
        if self._client is not None:
            return True
        try:
            self._client = await rc.RelayClient.connect(self._relay_url, self.peer, self.link)
        except rc.RelayError as exc:
            log.warning("%s", exc)
            self.call.relay, self.call.state, self.call.reason = False, "error", str(exc)
            await self.push_status()
            return False
        self.call.relay = True
        if self.call.state == "error":
            self.call.state, self.call.reason = "idle", None
        self._reader = asyncio.create_task(self._read_relay(self._client))
        await self.push_status()
        return True

    async def _read_relay(self, client: rc.RelayClient) -> None:
        async for msg in client.messages():
            if msg.get("type") == "frame" and msg.get("call_id") == self.call.call_id:
                await self._play_incoming(msg)
                continue
            if self.call.on_relay(msg):
                await self.push_status()
        # The relay went away: any call on it is gone too.
        self._client, self._reader = None, None
        self.call.relay = False
        if self.call.state in ("calling", "connected"):
            self.call.state, self.call.ptt = "error", False
        self.call.reason = "relay_closed"
        await self.push_status()

    async def _play_incoming(self, msg: dict[str, Any]) -> None:
        """Reverse direction: decode tier-1 audio from the callee and hand it to the browser."""
        if msg.get("kind") != "audio" or msg.get("tier") != 1:
            return
        if self._decoder is None:
            self._decoder = OpusDecoder()
        try:
            pcm = self._decoder.decode_frame(rc.frame_payload(msg))
        except ValueError as exc:
            log.warning("bad incoming frame on %s: %s", self.call.call_id, exc)
            return
        await self._send_bytes(pcm)

    async def handle_text(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "call":
            await self._dial(bool(msg.get("kadem", False)))
        elif kind == "ptt":
            await self._ptt(bool(msg.get("down", False)))
        elif kind == "hangup":
            await self._hangup()
        else:
            log.warning("unknown browser message %r", kind)

    async def handle_pcm(self, pcm: bytes) -> None:
        if not (self.call.ptt and self.call.state == "connected" and self._encoder):
            return
        self._pending_pcm += len(pcm)
        await self._send_frames(self._encoder.encode_frames(pcm))

    async def _send_frames(self, payloads: list[bytes]) -> None:
        if not payloads or self._client is None or self.call.call_id is None:
            return
        for payload in payloads:
            self._pending_pcm -= FRAME_PCM_BYTES
            msg = rc.frame(
                self.call.call_id, self.call.next_seq(), self.call.tier, "audio", payload
            )
            await self._client.send(msg)
            self.call.count_sent(payload)
        await self.push_status()

    async def _flush(self) -> None:
        """Pad the last partial frame with silence so the end of an utterance is not lost."""
        if self._encoder is None or self._pending_pcm <= 0:
            return
        pad = FRAME_PCM_BYTES - self._pending_pcm  # pending is always below one frame
        self._pending_pcm += pad
        await self._send_frames(self._encoder.encode_frames(bytes(pad)))

    async def _dial(self, kadem: bool) -> None:
        if self.call.state in ("calling", "connected"):
            return
        if not await self.connect_relay() or self._client is None:
            return
        self.call.start(new_call_id(self.peer), kadem)
        self._encoder, self._decoder, self._pending_pcm = OpusEncoder(), None, 0
        assert self.call.call_id is not None
        req = rc.call_request(self.call.call_id, 1, kadem, True, self.peer, LIVE_LABEL)
        await self._client.send(req)
        await self.push_status()

    async def _ptt(self, down: bool) -> None:
        if self.call.state != "connected":
            return
        if not down:
            await self._flush()
        self.call.ptt = down
        await self.push_status()

    async def _hangup(self) -> None:
        if self.call.state not in ("calling", "connected") or self.call.call_id is None:
            return
        await self._flush()
        if self._client is not None:
            await self._client.send(rc.hangup(self.call.call_id))
        self.call.state, self.call.ptt, self.call.reason = "ended", False, None
        await self.push_status()

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self._hangup()
        if self._reader is not None:
            self._reader.cancel()
        if self._client is not None:
            await self._client.close()
        self._client = self._reader = None


def create_app(relay_url: str | None = None, peer: str = "mac", link: str = "main") -> FastAPI:
    app = FastAPI(title="Kadem edge")
    url = relay_url or rc.relay_url()

    @app.get("/")
    async def caller_page() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    @app.websocket("/ws/caller")
    async def caller_ws(ws: WebSocket) -> None:
        await ws.accept()
        lock = asyncio.Lock()

        async def send_json(msg: dict[str, Any]) -> None:
            async with lock:
                await ws.send_text(json.dumps(msg))

        async def send_bytes(data: bytes) -> None:
            async with lock:
                await ws.send_bytes(data)

        session = EdgeSession(send_json, send_bytes, url, peer, link)
        await session.connect_relay()
        try:
            while True:
                event = await ws.receive()
                if event["type"] == "websocket.disconnect":
                    break
                if event.get("bytes") is not None:
                    await session.handle_pcm(event["bytes"])
                elif event.get("text") is not None:
                    try:
                        await session.handle_text(json.loads(event["text"]))
                    except (ValueError, AttributeError) as exc:
                        log.warning("bad browser message: %s", exc)
        finally:
            await session.close()

    return app
