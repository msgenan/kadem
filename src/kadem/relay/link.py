"""Relay link model (contract 4.4): admission, token-bucket FIFO queue, loss, latency.

Pure logic with an injected clock (`now_ms`) and random source so tests run without waiting.
1 kbps is exactly 1 bit per millisecond, which keeps the arithmetic below simple.
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass
from typing import Literal

# Reserved capacity per tier (contract 4.2). Tier 3 and text frames are best-effort.
TIER_KBPS: dict[int, float] = {1: 6.0, 2: 1.1, 3: 0.0}
ADMISSION_SHARE = 0.9
_EPS = 1e-9


@dataclass
class LinkConfig:
    link_kbps: float = 64.0
    latency_ms: int = 20  # contract 4.4 (#155): the stage value, not a slow line
    loss_pct: float = 0.0
    queue_ms_max: int = 1500
    overhead_bytes: int = 0

    def as_dict(self) -> dict[str, float | int]:
        return asdict(self)


@dataclass(frozen=True)
class Outcome:
    """What happens to one frame. `t_ms` is the delivery time, or the drop time if dropped."""

    delivered: bool
    t_ms: int
    reason: Literal["queue", "loss"] | None = None


class Link:
    """One shared bottleneck toward the callee.

    The queue is a fluid FIFO: `_backlog_bits` drains at `link_kbps`. A frame waits behind the
    backlog; if that wait exceeds `queue_ms_max` it is dropped, otherwise it is transmitted, then
    lost with probability `loss_pct`, otherwise delivered after `latency_ms`.
    """

    def __init__(self, config: LinkConfig | None = None, rng: random.Random | None = None) -> None:
        self.config = config or LinkConfig()
        self._rng = rng or random.Random()
        self._reservations: dict[str, float] = {}
        self._backlog_bits = 0.0
        self._last_ms: int | None = None

    # --- admission -------------------------------------------------------------------------

    @property
    def reserved_kbps(self) -> float:
        return sum(self._reservations.values())

    def try_reserve(self, call_id: str, tier: int) -> bool:
        """Reserve the tier's rate for a call (new call or tier change). False means busy."""
        need = TIER_KBPS[tier]
        others = self.reserved_kbps - self._reservations.get(call_id, 0.0)
        if need > 0 and others + need > ADMISSION_SHARE * self.config.link_kbps + _EPS:
            return False
        self._reservations[call_id] = need
        return True

    def release(self, call_id: str) -> None:
        self._reservations.pop(call_id, None)

    # --- queue -----------------------------------------------------------------------------

    def _drain(self, now_ms: int) -> None:
        if self._last_ms is not None and now_ms > self._last_ms:
            sent = (now_ms - self._last_ms) * self.config.link_kbps
            self._backlog_bits = max(0.0, self._backlog_bits - sent)
        if self._last_ms is None or now_ms > self._last_ms:
            self._last_ms = now_ms

    def queued_bytes(self, now_ms: int) -> int:
        self._drain(now_ms)
        return round(self._backlog_bits / 8)

    def update(self, now_ms: int, **fields: float) -> LinkConfig:
        """Change config fields. The backlog drains at the old rate up to `now_ms` first."""
        self._drain(now_ms)
        for name, value in fields.items():
            if not hasattr(self.config, name):
                raise KeyError(name)
            current = getattr(self.config, name)
            setattr(self.config, name, type(current)(value))
        return self.config

    def wire_bytes(self, payload_len: int) -> int:
        return payload_len + self.config.overhead_bytes

    def send(self, now_ms: int, payload_len: int) -> Outcome:
        """Offer one frame of `payload_len` payload bytes to the link at `now_ms`."""
        self._drain(now_ms)
        cfg = self.config
        wait_ms = self._backlog_bits / cfg.link_kbps
        if wait_ms > cfg.queue_ms_max:
            return Outcome(False, now_ms, "queue")
        self._backlog_bits += self.wire_bytes(payload_len) * 8
        sent_ms = now_ms + self._backlog_bits / cfg.link_kbps
        if cfg.loss_pct > 0 and self._rng.random() * 100 < cfg.loss_pct:
            return Outcome(False, round(sent_ms), "loss")
        return Outcome(True, round(sent_ms + cfg.latency_ms))
