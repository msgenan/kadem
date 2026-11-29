"""Relay server (contract section 4): peers, calls, frames and acks over links, control API.

Frames arrive as JSON or, from peers that asked for it in `hello`, as binary frames
(`kadem.gateway.frames`, contract 4.3); both go through the same link accounting.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from kadem.gateway import frames
from kadem.relay.capacity import calls_that_fit, tier3_rate_kbps
from kadem.relay.link import TIER_KBPS, Link, LinkConfig, Outcome
from kadem.relay.metrics import LinkWindow, WindowFrame

log = logging.getLogger("kadem.relay")

MONITOR_INTERVAL_S = 0.25
WEB_DIR = Path(__file__).resolve().parents[3] / "web" / "relay"
# The live dashboard's files (#149), served under /dashboard/<name>;
# nothing else in web/relay is reachable there.
DASHBOARD_ASSETS = (
    "tokens.css",
    "dashboard.css",
    "dashboard-model.js",
    "dashboard-drawer.js",
    "dashboard.js",
    "dashboard-terraces.webp",
    "dashboard-tier-1.svg",
    "dashboard-tier-2.svg",
    "dashboard-tier-3.svg",
)


def epoch_ms() -> int:
    return int(time.time() * 1000)


class Peer:
    """One connected peer. Outgoing messages go through a queue so sends never interleave."""

    def __init__(self, name: str, link: str, ws: WebSocket, binary: bool = False) -> None:
        self.name = name
        self.link = link
        self.ws = ws
        self.binary = binary  # asked for binary frames in `hello` (4.1)
        self.out: asyncio.Queue[dict[str, Any] | bytes] = asyncio.Queue()

    def send(self, msg: dict[str, Any] | bytes) -> None:
        self.out.put_nowait(msg)

    async def run_writer(self) -> None:
        try:
            while True:
                msg = await self.out.get()
                if isinstance(msg, bytes):
                    await self.ws.send_bytes(msg)
                else:
                    await self.ws.send_text(json.dumps(msg, ensure_ascii=False))
        except (WebSocketDisconnect, RuntimeError) as exc:
            log.info("writer for %s stopped: %s", self.name, exc)


@dataclass
class Call:
    call_id: str
    caller: str
    callee: str
    link: str
    tier: int
    request: dict[str, Any]
    bytes_sent: int = 0
    delivered: int = 0
    dropped: int = 0
    dropped_stale: int = 0  # old-tier audio dropped from the queue on a step down (4.2)
    # Tier-3 payload and time, for the measured tier-3 rate behind `fits` (contract 4.4).
    tier3_bytes: int = 0
    tier3_ms: int = 0
    tier3_since_ms: int | None = None
    leg: int | None = None  # short id for binary frames (4.2), None = JSON frames only
    seq_top: dict[str, int] = field(default_factory=dict[str, int])  # sender -> highest full seq

    def other(self, peer: str) -> str:
        return self.callee if peer == self.caller else self.caller

    def set_tier(self, tier: int, now_ms: int) -> None:
        if self.tier3_since_ms is not None:
            self.tier3_ms += max(0, now_ms - self.tier3_since_ms)
            self.tier3_since_ms = None
        self.tier = tier
        if tier == 3:
            self.tier3_since_ms = now_ms

    def tier3_sample(self, now_ms: int) -> tuple[int, int]:
        ms = self.tier3_ms
        if self.tier3_since_ms is not None:
            ms += max(0, now_ms - self.tier3_since_ms)
        return self.tier3_bytes, ms


@dataclass
class _Pending:
    """A frame on its way: on the link, or waiting for its delivery (or drop) callback."""

    sender: Peer
    call: Call
    seq: Any
    msg: dict[str, Any]
    raw: bytes | None
    kind: Any
    tier: int
    outcome: Outcome
    frame: WindowFrame
    handle: asyncio.TimerHandle | None = None


class Relay:
    """All relay state. `handle` is synchronous; delayed deliveries use the running event loop."""

    def __init__(
        self, clock: Callable[[], int] = epoch_ms, rng: random.Random | None = None
    ) -> None:
        self.clock = clock
        self.rng = rng or random.Random()
        self.links: dict[str, Link] = {}
        self.peers: dict[str, Peer] = {}
        self.calls: dict[str, Call] = {}
        self.windows: dict[str, LinkWindow] = {}
        self.peer_metrics: dict[str, dict[str, Any]] = {}
        self.legs: dict[int, str] = {}  # binary-frame short id -> call_id
        self._next_leg = frames.LEG_MIN
        self._pending: dict[int, _Pending] = {}  # link key -> frame not settled yet
        self._next_key = 0

    # --- links -----------------------------------------------------------------------------

    def link(self, name: str) -> Link:
        if name not in self.links:
            self.links[name] = Link(LinkConfig(), self.rng)
            self.windows[name] = LinkWindow()
        return self.links[name]

    def stats(self) -> dict[str, Any]:
        now = self.clock()
        links: dict[str, Any] = {}
        for name, link in self.links.items():
            calls = [c for c in self.calls.values() if c.link == name]
            tier3 = tier3_rate_kbps(c.tier3_sample(now) for c in calls if c.tier == 3)
            links[name] = {
                **link.config.as_dict(),
                "reserved_kbps": round(link.reserved_kbps, 3),
                "queued_bytes": link.queued_bytes(now),
                "calls": {
                    c.call_id: {
                        "tier": c.tier,
                        "caller": c.caller,
                        "callee": c.callee,
                        "bytes_sent": c.bytes_sent,
                        "delivered": c.delivered,
                        "dropped": c.dropped,
                        "dropped_stale": c.dropped_stale,
                    }
                    for c in calls
                },
                "window": self.windows[name].snapshot(now),
                "fits": calls_that_fit(link.config.link_kbps, tier3),
            }
        return {"t_ms": now, "links": links, "peers": dict(self.peer_metrics)}

    # --- peers -----------------------------------------------------------------------------

    def connect(self, name: str, link: str, ws: WebSocket, binary: bool = False) -> Peer | None:
        if name in self.peers:
            return None
        peer = Peer(name, link, ws, binary)
        self.peers[name] = peer
        self.link(link)
        welcome: dict[str, Any] = {"type": "welcome", "peer": name, "link": link}
        if binary:
            welcome["binary"] = True
        peer.send(welcome)
        return peer

    def disconnect(self, peer: Peer) -> None:
        if self.peers.get(peer.name) is not peer:
            return
        del self.peers[peer.name]
        self.peer_metrics.pop(peer.name, None)
        for call in [c for c in self.calls.values() if peer.name in (c.caller, c.callee)]:
            self._end_call(call, notify=call.other(peer.name))

    def _send_to(self, name: str, msg: dict[str, Any]) -> None:
        peer = self.peers.get(name)
        if peer is not None:
            peer.send(msg)

    def _alloc_leg(self, call_id: str) -> int | None:
        """The next free short id, round robin so a just-freed id is not reused at once."""
        span = frames.LEG_MAX - frames.LEG_MIN + 1
        for i in range(span):
            leg = frames.LEG_MIN + (self._next_leg - frames.LEG_MIN + i) % span
            if leg not in self.legs:
                self.legs[leg] = call_id
                self._next_leg = frames.LEG_MIN + (leg - frames.LEG_MIN + 1) % span
                return leg
        return None

    def _end_call(self, call: Call, notify: str) -> None:
        self.calls.pop(call.call_id, None)
        if call.leg is not None:
            self.legs.pop(call.leg, None)
        self.link(call.link).release(call.call_id)
        self._send_to(notify, {"type": "hangup", "call_id": call.call_id})

    # --- messages --------------------------------------------------------------------------

    def handle(self, peer: Peer, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "call_request":
            self._call_request(peer, msg)
        elif kind == "tier_change":
            self._tier_change(peer, msg)
        elif kind == "hangup":
            call = self.calls.get(msg["call_id"])
            if call is not None and peer.name in (call.caller, call.callee):
                self._end_call(call, notify=call.other(peer.name))
        elif kind == "frame":
            self._frame(peer, msg)
        elif kind == "metrics":
            self._metrics(peer, msg)
        else:
            log.warning("peer %s sent unknown message type %r", peer.name, kind)

    def _call_request(self, peer: Peer, msg: dict[str, Any]) -> None:
        call_id = str(msg["call_id"])
        tier = int(msg["tier"])
        callee = str(msg["to"])

        def busy(reason: str) -> None:
            peer.send({"type": "call_busy", "call_id": call_id, "tier": tier, "reason": reason})
            if callee in self.peers and callee != peer.name:
                notice = {"call_id": call_id, "link": peer.link, "reason": reason}
                self._send_to(callee, {"type": "call_busy_notice", **notice, "t_ms": self.clock()})

        if tier not in TIER_KBPS:
            return busy("bad_tier")
        if call_id in self.calls:
            return busy("call_id_in_use")
        if callee not in self.peers or callee == peer.name:
            return busy("callee_offline")
        if not self.link(peer.link).try_reserve(call_id, tier):
            return busy("no_capacity")
        call = Call(call_id, peer.name, callee, peer.link, tier, msg)
        call.set_tier(tier, self.clock())
        self.calls[call_id] = call
        if peer.binary:
            call.leg = self._alloc_leg(call_id)
        accepted: dict[str, Any] = {"type": "call_accepted", "call_id": call_id, "tier": tier}
        incoming = {**msg, "type": "call_incoming", "link": peer.link, "t_ms": self.clock()}
        if call.leg is not None:
            accepted["leg"] = call.leg
            if self.peers[callee].binary:
                incoming["leg"] = call.leg
        peer.send(accepted)
        self._send_to(callee, incoming)

    def _tier_change(self, peer: Peer, msg: dict[str, Any]) -> None:
        call_id = str(msg["call_id"])
        tier = int(msg["tier"])
        call = self.calls.get(call_id)
        if call is None or call.caller != peer.name or tier not in TIER_KBPS:
            reason = "bad_tier" if call is not None and tier not in TIER_KBPS else "no_call"
            peer.send({"type": "tier_busy", "call_id": call_id, "tier": tier, "reason": reason})
            return
        if not self.link(call.link).try_reserve(call_id, tier):
            peer.send(
                {"type": "tier_busy", "call_id": call_id, "tier": tier, "reason": "no_capacity"}
            )
            return
        old = call.tier
        call.set_tier(tier, self.clock())
        peer.send({"type": "tier_accepted", "call_id": call_id, "tier": tier})
        self._send_to(call.callee, {"type": "tier_changed", "call_id": call_id, "tier": tier})
        if tier > old:  # a step down: the old tier's queued audio would only delay the new one
            self._drop_stale(call, tier)

    def _frame(self, peer: Peer, msg: dict[str, Any]) -> None:
        call = self.calls.get(str(msg["call_id"]))
        if call is None or peer.name not in (call.caller, call.callee):
            log.debug("frame for unknown call %r from %s", msg.get("call_id"), peer.name)
            return
        try:
            payload_len = len(base64.b64decode(msg.get("payload_b64", ""), validate=True))
        except (binascii.Error, ValueError):
            log.warning("bad payload_b64 from %s on %s", peer.name, call.call_id)
            return
        seq = msg.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool):  # a binary frame may follow (4.3)
            call.seq_top[peer.name] = max(call.seq_top.get(peer.name, seq), seq)
        self._carry(peer, call, payload_len, msg.get("tier"), seq, msg, None)

    def handle_binary(self, peer: Peer, data: bytes) -> None:
        """A binary frame (4.3): the same link accounting as `_frame`, with `seq` restored."""
        try:
            frame = frames.decode(data)
        except ValueError as exc:
            log.warning("peer %s sent a bad binary frame: %s", peer.name, exc)
            return
        call = self.calls.get(self.legs.get(frame.leg, ""))
        if not peer.binary or call is None or peer.name not in (call.caller, call.callee):
            log.debug("binary frame for unknown leg %d from %s", frame.leg, peer.name)
            return
        top = call.seq_top.get(peer.name)
        seq = frames.restore_seq(top, frame.seq)
        call.seq_top[peer.name] = seq if top is None else max(top, seq)
        t_send = frames.nearest(self.clock(), frame.t_send_ms, frames.TIME_BITS)
        msg = frames.to_message(frame, call.call_id, seq, t_send)
        self._carry(peer, call, len(frame.payload), frame.tier, seq, msg, data)

    def _carry(
        self,
        peer: Peer,
        call: Call,
        payload_len: int,
        tier: Any,
        seq: Any,
        msg: dict[str, Any],
        raw: bytes | None,
    ) -> None:
        """Put one frame on the call's link; `raw` is the binary message it came as, if any."""
        link = self.link(call.link)
        now = self.clock()
        key = self._next_key
        self._next_key += 1
        outcome = link.send(now, payload_len, key)
        wire = link.wire_bytes(payload_len)
        call.bytes_sent += wire
        if isinstance(tier, bool) or not isinstance(tier, int) or tier not in TIER_KBPS:
            tier = call.tier
        frame = self.windows[call.link].record(now, tier, payload_len, wire, outcome)
        if tier == 3 and call.tier == 3:
            call.tier3_bytes += payload_len
        pending = _Pending(peer, call, seq, msg, raw, msg.get("kind"), tier, outcome, frame)
        self._pending[key] = pending
        self._schedule(key, pending, now)

    def _schedule(self, key: int, pending: _Pending, now: int) -> None:
        if pending.handle is not None:
            pending.handle.cancel()
        delay_s = max(0, pending.outcome.t_ms - now) / 1000
        loop = asyncio.get_running_loop()
        pending.handle = loop.call_later(delay_s, self._settle_key, key)

    def _settle_key(self, key: int) -> None:
        pending = self._pending.pop(key, None)
        if pending is not None:
            self._settle(pending)

    def _drop_stale(self, call: Call, tier: int) -> None:
        """A step down to `tier` was accepted: drop the call's queued audio of a lower tier number.

        Frames that have not started on the wire go (ack `delivered:false`, counted in
        `dropped_stale`); everything queued behind them on the link leaves earlier. Text frames
        (`intro`, `utterance`) always stay (contract 4.2).
        """
        keys = {
            k
            for k, p in self._pending.items()
            if p.call is call and p.kind == "audio" and p.tier < tier
        }
        if not keys:
            return
        now = self.clock()
        dropped, earlier = self.link(call.link).drop_waiting(now, keys)
        for key in dropped:
            pending = self._pending.pop(key)
            if pending.handle is not None:
                pending.handle.cancel()
            pending.outcome = Outcome(False, now, "stale")
            pending.frame.delivered, pending.frame.stale = False, True
            pending.frame.t_outcome_ms = now
            self._settle(pending)
        for key, ms in earlier.items():
            pending = self._pending.get(key)
            if pending is None:
                continue
            t_ms = max(now, round(pending.outcome.t_ms - ms))
            pending.outcome = replace(pending.outcome, t_ms=t_ms)
            pending.frame.t_outcome_ms = t_ms
            self._schedule(key, pending, now)

    def _metrics(self, peer: Peer, msg: dict[str, Any]) -> None:
        """Keep the peer's last view of its calls for the monitor (4.5); not forwarded."""
        if not isinstance(msg.get("legs"), list):
            log.warning("peer %s sent metrics without a legs list", peer.name)
            return
        self.peer_metrics[peer.name] = msg

    def _settle(self, pending: _Pending) -> None:
        """At delivery (or drop) time: forward the frame and ack the sender.

        A binary frame goes on unchanged to a callee that asked for binary frames, as JSON to
        any other; a JSON frame stays JSON.
        """
        sender, call, seq, msg, raw = (
            pending.sender,
            pending.call,
            pending.seq,
            pending.msg,
            pending.raw,
        )
        outcome = pending.outcome
        if outcome.delivered:
            call.delivered += 1
            dest = self.peers.get(call.other(sender.name))
            if call.call_id in self.calls and dest is not None:
                if raw is not None and dest.binary:
                    dest.send(raw)
                else:
                    dest.send({**msg, "t_recv_ms": outcome.t_ms})
        elif outcome.reason == "stale":
            call.dropped_stale += 1
        else:
            call.dropped += 1
        if self.peers.get(sender.name) is sender:
            sender.send(
                {
                    "type": "ack",
                    "call_id": call.call_id,
                    "seq": seq,
                    "delivered": outcome.delivered,
                    "t_deliver_ms": outcome.t_ms,
                }
            )


class LinkUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    link_kbps: float | None = Field(default=None, gt=0)
    latency_ms: int | None = Field(default=None, ge=0)
    loss_pct: float | None = Field(default=None, ge=0, le=100)
    queue_ms_max: int | None = Field(default=None, ge=0)
    overhead_bytes: int | None = Field(default=None, ge=0)


def create_app(relay: Relay | None = None) -> FastAPI:
    relay = relay or Relay()
    relay.link("main")
    app = FastAPI(title="Kadem relay")
    app.state.relay = relay

    @app.get("/")
    async def control_page() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    @app.get("/dashboard")
    async def dashboard_page() -> FileResponse:
        return FileResponse(WEB_DIR / "dashboard.html")

    @app.get("/dashboard/{name}")
    async def dashboard_asset(name: str) -> FileResponse:
        if name not in DASHBOARD_ASSETS:
            raise HTTPException(404)
        return FileResponse(WEB_DIR / name)

    @app.get("/api/links")
    async def get_links() -> dict[str, Any]:
        return {name: link.config.as_dict() for name, link in relay.links.items()}

    @app.put("/api/links/{name}")
    async def put_link(name: str, update: LinkUpdate) -> dict[str, Any]:
        fields = update.model_dump(exclude_none=True)
        return relay.link(name).update(relay.clock(), **fields).as_dict()

    @app.get("/api/stats")
    async def get_stats() -> dict[str, Any]:
        return relay.stats()

    @app.websocket("/ws/monitor")
    async def monitor(ws: WebSocket) -> None:
        await ws.accept()
        try:
            while True:
                await ws.send_text(json.dumps(relay.stats(), ensure_ascii=False))
                await asyncio.sleep(MONITOR_INTERVAL_S)
        except (WebSocketDisconnect, RuntimeError):
            return

    @app.websocket("/ws/peer")
    async def peer_ws(ws: WebSocket) -> None:
        await ws.accept()
        try:
            hello = json.loads(await ws.receive_text())
        except WebSocketDisconnect:
            return
        except (json.JSONDecodeError, KeyError):  # KeyError: a binary message
            hello = None
        if not isinstance(hello, dict):
            hello = {}
        name, link = hello.get("peer"), hello.get("link", "main")
        if hello.get("type") != "hello" or not isinstance(name, str) or not isinstance(link, str):
            await ws.close(code=1008, reason="expected hello")
            return
        peer = relay.connect(name, link, ws, binary=hello.get("binary") is True)
        if peer is None:
            await ws.close(code=1008, reason="peer_in_use")
            return
        writer = asyncio.create_task(peer.run_writer())
        try:
            while True:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":
                    break
                data = message.get("bytes")
                if data is not None:
                    relay.handle_binary(peer, data)
                    continue
                text = message.get("text") or ""
                try:
                    msg = json.loads(text)
                    if not isinstance(msg, dict):
                        raise TypeError("message is not a JSON object")
                    relay.handle(peer, msg)
                except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                    log.warning("peer %s sent a bad message (%s): %.200s", name, exc, text)
        except WebSocketDisconnect:
            pass
        finally:
            relay.disconnect(peer)
            writer.cancel()

    return app
