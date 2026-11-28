"""Fake relay monitor for the live dashboard (G9) until the real metrics land (G8).

It serves `web/relay/dashboard.html` and a `WS /ws/monitor` that pushes the v2 `/api/stats` shape
(contract 4.4 `window`, `fits`, `peers`; 4.5 `metrics`) 4 times a second for links `a-b` and `b-a`.
A fixed scenario narrows each direction and opens it again, so the tiers step 1 -> 2 -> 3 -> 2 -> 1.
`PUT /api/links/{name}` (`link_kbps`, `latency_ms`, `loss_pct`) pins a direction, as on the relay.

    uv run python -m kadem.gateway.fake_monitor            # http://127.0.0.1:8650/dashboard

The stats are a pure function of the scenario clock (`stats_at`), so tests need no server.
The relay computes the real `fits` in G8 (`kadem.relay.capacity`); this copy uses the same formulas.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

WEB_DIR = Path(__file__).resolve().parents[3] / "web" / "relay"
DASHBOARD_FILES = ("dashboard.css", "dashboard.js", "tokens.css")
DEFAULT_PORT = 8650
INTERVAL_S = 0.25

TIER_KBPS = {1: 6.0, 2: 1.1}
TIER3_KBPS_DEFAULT = 0.11
# Typical payloads per frame (contract 3): 3 Opus packets, 4 Mimi frames, one AnlamPacket.
PAYLOAD_BYTES = {1: 48, 2: 45, 3: 138}
FRAME_MS = {1: 60, 2: 320, 3: 10_000}
LATENCY_MS = 20  # the relay's default (contract 4.4)
QUEUE_MS_MAX = 1500

# Link rate per direction over one cycle: (start second, kbps). Wide, narrow, very narrow, back.
SCENARIO: tuple[tuple[float, float], ...] = ((0, 64.0), (10, 3.0), (20, 0.6), (30, 3.0), (38, 64.0))
CYCLE_S = 48.0
PHASE_S = {"a-b": 0.0, "b-a": 24.0}
DOWN_LAG_S = 1.5  # tier selection reacts to a narrower link after this long
UP_LAG_S = 3.0  # and climbs back only after the link has been wide this long


def _floor(x: float) -> int:
    """Floor that forgives float noise: 0.6 / 0.2 is 2.9999999999999996 and must count as 3."""
    return math.floor(x + 1e-9)


def fits(link_kbps: float, tier3_kbps: float = TIER3_KBPS_DEFAULT) -> dict[str, float | int]:
    """Calls of each kind that fit in `link_kbps` (contract 4.4 `fits`)."""
    return {
        "1": _floor(0.9 * link_kbps / TIER_KBPS[1]),
        "2": _floor(0.9 * link_kbps / TIER_KBPS[2]),
        "3": _floor(link_kbps / tier3_kbps),
        "g711": _floor(link_kbps / 64),
        "amr": _floor(link_kbps / 12.2),
        "g729": _floor(link_kbps / 8),
        "tier3_kbps": tier3_kbps,
    }


def best_tier(link_kbps: float) -> int:
    """The lowest tier number whose rate is admitted on an empty link of `link_kbps`."""
    for tier in (1, 2):
        if 0.9 * link_kbps + 1e-9 >= TIER_KBPS[tier]:
            return tier
    return 3


def scenario_kbps(t_s: float, direction: str) -> float:
    s = (t_s + PHASE_S.get(direction, 0.0)) % CYCLE_S
    kbps = SCENARIO[0][1]
    for start, value in SCENARIO:
        if s >= start:
            kbps = value
    return kbps


def scenario_tier(t_s: float, direction: str) -> int:
    """Tier the gateway would be on: the worst tier the link asked for over the lag window."""
    steps = int((UP_LAG_S - DOWN_LAG_S) / 0.25) + 1
    times = [t_s - DOWN_LAG_S - i * 0.25 for i in range(steps)]
    return max(best_tier(scenario_kbps(t, direction)) for t in times)


def _tier_rate(tier: int) -> float:
    return PAYLOAD_BYTES[tier] * 8 / FRAME_MS[tier]


def _window(
    tier: int,
    link_kbps: float,
    t_s: float,
    latency_ms: float = LATENCY_MS,
    link_loss_pct: float = 0.0,
) -> dict[str, Any]:
    """What the link carried over the last 2 s for a call on `tier` (contract 4.4 `window`).

    `link_loss_pct` is the link's own random loss (4.4), applied after the queue drops.
    """
    offered = _tier_rate(tier)
    over = offered / link_kbps if link_kbps > 0 else math.inf
    wobble = (math.sin(t_s * 2.1) + 1) / 2  # 0..1, keeps the figures alive
    if over <= 0.9:
        loss = 0.0
        delay = latency_ms + 4 + 10 * wobble
    else:  # tier selection has not caught up yet: the queue fills, then frames drop
        loss = min(95.0, (1 - 1 / over) * 100)
        delay = latency_ms + QUEUE_MS_MAX * min(1.0, over / 4)
    loss = 100 - (100 - loss) * (100 - link_loss_pct) / 100
    payload: int | None = PAYLOAD_BYTES[tier] + (round(4 * wobble) if tier == 1 else 0)
    if tier < 3:
        frames = round(2000 / FRAME_MS[tier])
        tx_kbps = min(offered, link_kbps) * (1 - loss / 100)
    else:  # one utterance packet every 10 s: the 2 s window holds it a fifth of the time
        frames = 1 if t_s % 10 < 2 else 0
        payload = PAYLOAD_BYTES[3] + round(30 * math.sin(t_s / 3)) if frames else None
        tx_kbps = (payload or 0) * 8 / 2000
    dropped = round(frames * loss / 100)
    delivered = frames - dropped
    if not delivered:
        tx_kbps = 0.0
    return {
        "window_ms": 2000,
        "tx_kbps": round(tx_kbps, 3),
        "frames": frames,
        "delivered": delivered,
        "dropped": dropped,
        "loss_pct": round(loss, 1),
        "delay_ms_p50": round(delay) if delivered else None,
        "payload_bytes_avg": float(payload) if payload is not None else None,
        "payload_bytes_last": payload,
    }


def direction_stats(
    direction: str,
    t_s: float,
    link_kbps: float,
    tier: int,
    latency_ms: float = LATENCY_MS,
    loss_pct: float = 0.0,
) -> dict[str, Any]:
    window = _window(tier, link_kbps, t_s, latency_ms, loss_pct)
    window["by_tier"] = {str(tier): dict(window)} if window["frames"] else {}
    reserved = TIER_KBPS.get(tier, 0.0)
    src, dst = direction.split("-")
    call_id = f"gw-{src}-1"
    return {
        "link_kbps": link_kbps,
        "latency_ms": latency_ms,
        "loss_pct": loss_pct,
        "queue_ms_max": QUEUE_MS_MAX,
        "overhead_bytes": 0,
        "reserved_kbps": reserved,
        "queued_bytes": 0,
        "calls": {
            call_id: {
                "tier": tier,
                "caller": f"gw-{src}",
                "callee": f"gw-{dst}",
                "bytes_sent": round(t_s * 1000 * _tier_rate(tier) / 8),
                "delivered": round(t_s * 3),
                "dropped": 0,
            }
        },
        "window": window,
        "fits": fits(link_kbps),  # the long-run tier-3 average is the default 0.11 kbps
    }


def metrics_leg(direction: str, tier: int, window: Mapping[str, Any]) -> dict[str, Any]:
    """The sending gateway's `metrics` leg for `direction` (contract 4.5, role tx)."""
    loss = window["loss_pct"]
    verdict = "good" if loss == 0 and tier == 1 else ("bad" if loss > 5 else "ok")
    return {
        "call_id": f"gw-{direction[0]}-1",
        "pair": "p1",
        "dir": direction,
        "role": "tx",
        "tier": tier,
        "auto": True,
        "kadem": True,
        "verdict": verdict,
        "codec_ready": {"2": True, "tts": True},
        "tx_kbps": window["tx_kbps"],
        "tx_frames": window["frames"],
        "tx_bytes": window["payload_bytes_last"],
        "payload_bytes_last": window["payload_bytes_last"],
        "delay_ms": window["delay_ms_p50"],
        "loss_pct": loss,
    }


def stats_at(t_s: float, manual: Mapping[str, Mapping[str, float]] | None = None) -> dict[str, Any]:
    """The `/ws/monitor` message at scenario second `t_s`.

    `manual` pins directions: `{"a-b": {"link_kbps", "latency_ms", "loss_pct"}}` (any subset).
    """
    manual = manual or {}
    links: dict[str, Any] = {}
    peers: dict[str, Any] = {}
    for direction in PHASE_S:
        pin = manual.get(direction, {})
        if "link_kbps" in pin:
            kbps = pin["link_kbps"]
            tier = best_tier(kbps)
        else:
            kbps, tier = scenario_kbps(t_s, direction), scenario_tier(t_s, direction)
        latency = pin.get("latency_ms", LATENCY_MS)
        loss = pin.get("loss_pct", 0.0)
        links[direction] = direction_stats(direction, t_s, kbps, tier, latency, loss)
        peer = f"gw-{direction[0]}"
        leg = metrics_leg(direction, tier, links[direction]["window"])
        peers[peer] = {"type": "metrics", "t_ms": round(t_s * 1000), "legs": [leg]}
    return {"t_ms": round(t_s * 1000), "links": links, "peers": peers}


def empty_stats(t_s: float) -> dict[str, Any]:
    """A relay with no gateway connected yet: no links, no peers (the dashboard's no-data state)."""
    return {"t_ms": round(t_s * 1000), "links": {}, "peers": {}}


class LinkUpdate(BaseModel):
    link_kbps: float | None = None
    latency_ms: float | None = Field(default=None, ge=0)
    loss_pct: float | None = Field(default=None, ge=0, le=100)


def create_app(start_s: float = 0.0) -> FastAPI:
    app = FastAPI(title="Kadem fake monitor")
    t0 = time.monotonic() - start_s
    manual: dict[str, dict[str, float]] = {}
    dropped: list[bool] = []

    def now_s() -> float:
        return time.monotonic() - t0

    @app.get("/dashboard")
    async def dashboard() -> FileResponse:
        return FileResponse(WEB_DIR / "dashboard.html")

    @app.get("/dashboard/{name}")
    async def dashboard_file(name: str) -> FileResponse:
        if name not in DASHBOARD_FILES:
            raise HTTPException(404)
        return FileResponse(WEB_DIR / name)

    @app.put("/api/links/{name}")
    async def put_link(name: str, update: LinkUpdate) -> dict[str, Any]:
        if name not in PHASE_S:
            raise HTTPException(404)
        if update.link_kbps is not None and update.link_kbps <= 0:
            manual.pop(name, None)  # back to the scenario
        else:
            manual.setdefault(name, {}).update(update.model_dump(exclude_none=True))
        return stats_at(now_s(), manual)["links"][name]

    @app.post("/api/scenario")
    async def resume_scenario() -> dict[str, bool]:
        manual.clear()
        return {"ok": True}

    @app.websocket("/ws/monitor")
    async def monitor(ws: WebSocket) -> None:
        """`?empty=1` sends no links; `?drop=N` streams N s, then refuses every later connection."""
        empty = ws.query_params.get("empty") == "1"
        drop = float(ws.query_params.get("drop", "0") or 0)
        if drop and dropped:  # refuse the handshake, so the page stays in its "koptu" state
            await ws.close()
            return
        await ws.accept()
        opened = time.monotonic()
        try:
            while True:
                if drop and time.monotonic() - opened > drop:
                    dropped.append(True)
                    await ws.close()
                    return
                t = now_s()
                msg = empty_stats(t) if empty else stats_at(t, manual)
                await ws.send_text(json.dumps(msg, ensure_ascii=False))
                await asyncio.sleep(INTERVAL_S)
        except (WebSocketDisconnect, RuntimeError):
            return

    return app


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Fake relay monitor for the live dashboard")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--start", type=float, default=0.0, help="scenario second to start at")
    args = parser.parse_args()
    print(f"Canlı ölçüm paneli: http://127.0.0.1:{args.port}/dashboard")
    uvicorn.run(create_app(args.start), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
