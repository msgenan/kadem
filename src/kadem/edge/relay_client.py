"""WebSocket client for the relay peer protocol (contract section 4.1-4.3).

Message builders are plain functions so they can be tested without a network. `RelayClient`
wraps one peer connection: it sends `hello`, waits for `welcome`, then exchanges JSON messages
(and, when asked for with `binary=True` and the relay agrees, binary frames of section 4.3).
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import time
from collections.abc import AsyncIterator
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

DEFAULT_RELAY_URL = "ws://127.0.0.1:8800"
WELCOME_TIMEOUT_S = 5.0


class RelayError(RuntimeError):
    """The relay refused the session or the connection failed."""


def epoch_ms() -> int:
    return int(time.time() * 1000)


def relay_url() -> str:
    return os.environ.get("KADEM_RELAY_URL", DEFAULT_RELAY_URL)


def peer_endpoint(base_url: str) -> str:
    """`ws://host:8800` -> `ws://host:8800/ws/peer` (an explicit `/ws/peer` is kept)."""
    base = base_url.rstrip("/")
    return base if base.endswith("/ws/peer") else f"{base}/ws/peer"


def hello(peer: str, link: str, binary: bool = False) -> dict[str, Any]:
    msg: dict[str, Any] = {"type": "hello", "peer": peer, "link": link}
    if binary:
        msg["binary"] = True
    return msg


def call_request(
    call_id: str,
    tier: int,
    kadem: bool,
    live: bool,
    caller_id: str,
    label: str,
    to: str = "112",
    *,
    pair: str | None = None,
    direction: str | None = None,
    dial: str | None = None,
) -> dict[str, Any]:
    """`pair`, `direction` (sent as `dir`) and `dial` are the gateway's optional fields
    (contract 8.3); each is added only when given, so the edge's message is unchanged."""
    msg: dict[str, Any] = {
        "type": "call_request",
        "call_id": call_id,
        "to": to,
        "tier": tier,
        "kadem": kadem,
        "live": live,
        "caller": {"id": caller_id, "label": label},
    }
    extra = {"pair": pair, "dir": direction, "dial": dial}
    msg.update({k: v for k, v in extra.items() if v is not None})
    return msg


def frame(
    call_id: str, seq: int, tier: int, kind: str, payload: bytes, t_send_ms: int | None = None
) -> dict[str, Any]:
    return {
        "type": "frame",
        "call_id": call_id,
        "seq": seq,
        "tier": tier,
        "kind": kind,
        "t_send_ms": epoch_ms() if t_send_ms is None else t_send_ms,
        "payload_b64": base64.b64encode(payload).decode("ascii"),
    }


def frame_payload(msg: dict[str, Any]) -> bytes:
    return base64.b64decode(msg.get("payload_b64", ""))


def tier_change(call_id: str, tier: int) -> dict[str, Any]:
    return {"type": "tier_change", "call_id": call_id, "tier": tier}


def hangup(call_id: str) -> dict[str, Any]:
    return {"type": "hangup", "call_id": call_id}


class RelayClient:
    """One peer session on the relay."""

    def __init__(self, ws: ClientConnection, peer: str, link: str, binary: bool = False) -> None:
        self._ws = ws
        self.peer = peer
        self.link = link
        self.binary = binary  # the relay's `welcome` said `"binary":true` (4.1)

    @classmethod
    async def connect(
        cls, base_url: str, peer: str, link: str = "main", *, binary: bool = False
    ) -> RelayClient:
        url = peer_endpoint(base_url)
        try:
            ws = await connect(url, open_timeout=WELCOME_TIMEOUT_S, max_size=2**20)
        except (OSError, TimeoutError) as exc:
            raise RelayError(f"cannot reach relay at {url}: {exc}") from exc
        try:
            await ws.send(json.dumps(hello(peer, link, binary)))
            reply = json.loads(await asyncio.wait_for(ws.recv(), WELCOME_TIMEOUT_S))
        except ConnectionClosed as exc:
            reason = exc.rcvd.reason if exc.rcvd else "closed"
            raise RelayError(f"relay refused peer {peer!r}: {reason}") from exc
        except TimeoutError as exc:
            await ws.close()
            raise RelayError("relay did not answer hello") from exc
        if reply.get("type") != "welcome":
            await ws.close()
            raise RelayError(f"expected welcome, got {reply.get('type')!r}")
        return cls(ws, peer, link, binary and reply.get("binary") is True)

    async def send(self, msg: dict[str, Any]) -> None:
        await self._ws.send(json.dumps(msg))

    async def send_bytes(self, data: bytes) -> None:
        """One binary WebSocket message (a binary frame, 4.3)."""
        await self._ws.send(data)

    async def incoming(self) -> AsyncIterator[dict[str, Any] | bytes]:
        """Yield relay messages until the connection closes: JSON as dicts, binary as bytes."""
        try:
            async for raw in self._ws:
                yield raw if isinstance(raw, bytes) else json.loads(raw)
        except ConnectionClosed:
            return

    async def messages(self) -> AsyncIterator[dict[str, Any]]:
        """Yield the JSON relay messages until the connection closes."""
        async for msg in self.incoming():
            if isinstance(msg, dict):
                yield msg

    async def close(self) -> None:
        await self._ws.close()
