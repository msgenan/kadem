"""Measured window metrics per link (contract 4.4, `links.<name>.window`).

Pure logic on the relay clock. A frame is recorded once, when it reaches the relay, together with
the outcome the link model already decided for it. Arrivals count at arrival time; deliveries and
drops count at the time they happen, so `tx_kbps` never runs ahead of what the link carried.
"""

from __future__ import annotations

import statistics
from collections import deque
from dataclasses import dataclass
from typing import Any

from kadem.relay.link import Outcome

WINDOW_MS = 2000


@dataclass(slots=True)
class WindowFrame:
    """One recorded frame. The relay revises the outcome when a step down drops the frame
    (`stale`) or moves it forward in the queue (contract 4.2)."""

    t_arrive_ms: int
    t_outcome_ms: int
    tier: int
    payload_bytes: int
    wire_bytes: int
    delivered: bool
    stale: bool = False


def _summary(
    frames: list[WindowFrame], start_ms: int, now_ms: int, window_ms: int
) -> dict[str, Any]:
    arrived = [f for f in frames if start_ms < f.t_arrive_ms <= now_ms]
    settled = [f for f in frames if start_ms < f.t_outcome_ms <= now_ms]
    delivered = [f for f in settled if f.delivered]
    stale = sum(f.stale for f in settled)
    dropped = len(settled) - len(delivered) - stale
    lossy = len(delivered) + dropped  # stale drops are not link loss
    delays = [f.t_outcome_ms - f.t_arrive_ms for f in delivered]
    payloads = [f.payload_bytes for f in arrived]
    return {
        "window_ms": window_ms,
        # 1 kbps is 1 bit per millisecond.
        "tx_kbps": round(sum(f.wire_bytes for f in delivered) * 8 / window_ms, 3),
        "frames": len(arrived),
        "delivered": len(delivered),
        "dropped": dropped,
        "dropped_stale": stale,
        "loss_pct": round(dropped / lossy * 100, 2) if lossy else 0.0,
        "delay_ms_p50": statistics.median(delays) if delays else None,
        "payload_bytes_avg": round(statistics.fmean(payloads), 1) if payloads else None,
        "payload_bytes_last": payloads[-1] if payloads else None,
    }


class LinkWindow:
    """Frames one link carried over the last `window_ms`: `(now - window_ms, now]`, relay clock."""

    def __init__(self, window_ms: int = WINDOW_MS) -> None:
        self.window_ms = window_ms
        self._frames: deque[WindowFrame] = deque()

    def record(
        self, now_ms: int, tier: int, payload_bytes: int, wire_bytes: int, outcome: Outcome
    ) -> WindowFrame:
        self._prune(now_ms)
        frame = WindowFrame(
            now_ms, outcome.t_ms, tier, payload_bytes, wire_bytes, outcome.delivered
        )
        self._frames.append(frame)
        return frame

    def _prune(self, now_ms: int) -> None:
        start = now_ms - self.window_ms
        while (
            self._frames and max(self._frames[0].t_arrive_ms, self._frames[0].t_outcome_ms) <= start
        ):
            self._frames.popleft()

    def snapshot(self, now_ms: int) -> dict[str, Any]:
        self._prune(now_ms)
        start = now_ms - self.window_ms
        frames = list(self._frames)
        out = _summary(frames, start, now_ms, self.window_ms)
        by_tier: dict[str, Any] = {}
        for tier in sorted({f.tier for f in frames}):
            part = _summary([f for f in frames if f.tier == tier], start, now_ms, self.window_ms)
            if part["frames"] or part["delivered"] or part["dropped"] or part["dropped_stale"]:
                by_tier[str(tier)] = part
        out["by_tier"] = by_tier
        return out
