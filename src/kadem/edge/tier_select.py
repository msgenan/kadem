"""Automatic tier selection with hysteresis: down fast, up slow, no flapping at the edge.

Pure logic on top of `measure.Sample` with an injected clock. The selector only proposes a tier;
the edge sends `tier_change` and reports the relay's answer back (`accepted` / `busy`), because
the relay's admission (contract 4.2) has the last word on going up.

- **Down:** the link is *bad* (loss or a delay that is not draining) on frames sent since the last
  change, and the last change is at least `settle_ms` old: ask for one tier lower at once.
  A refused down-step asks for the next tier below (tier 3 reserves nothing, so it is always free).
- **Up:** the link has been *good* (or silent: tier 3 and pauses send little or no audio) for
  `hold_ms` since the last change: ask for one tier higher. The relay refusing it (`tier_busy`)
  costs nothing, so the next try simply waits `hold_ms` again. Having to step down again within
  `probe_ms` means the try was premature and doubles `hold_ms` (up to `up_hold_max_ms`); an up-step
  that lasts `probe_ms` resets it.
- Between *good* and *bad* there is a band where nothing happens; it also resets the up timer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from kadem.edge.measure import Sample

TOP, BOTTOM = 1, 3
Verdict = Literal["good", "ok", "bad", "unknown"]


@dataclass(frozen=True)
class SelectConfig:
    min_frames: int = 3  # fewer settled frames than this tells nothing
    window_ms: tuple[int, int, int] = (2000, 4000, 4000)  # per tier: tier 2 sends 3 frames/s
    loss_bad: float = 0.2
    min_lost: int = 3  # one or two drops (e.g. the queue overflowing at a step) are not a trend
    loss_good: float = 0.03
    delay_bad_ms: float = 600.0
    delay_good_ms: float = 300.0
    drain_ms: float = (
        50.0  # delay falling faster than this: a queue draining, not a reason to go down
    )
    settle_ms: int = 2000  # no down-step sooner than this after a change
    up_hold_ms: int = 6000  # good this long before trying one tier up
    up_hold_max_ms: int = 64000
    probe_ms: int = 10000  # an up-step that must go down again within this was premature
    answer_ms: int = 3000  # forget a request the relay never answered


def verdict(s: Sample, cfg: SelectConfig) -> Verdict:
    if s.frames < cfg.min_frames:
        return "unknown"
    if s.loss >= cfg.loss_bad and s.frames - s.delivered >= cfg.min_lost:
        return "bad"
    draining = s.trend_ms is not None and s.trend_ms <= -cfg.drain_ms
    if s.delay_ms is not None and s.delay_ms >= cfg.delay_bad_ms and not draining:
        return "bad"
    if s.loss <= cfg.loss_good and (s.delay_ms is None or s.delay_ms <= cfg.delay_good_ms):
        return "good"
    return "ok"


class TierSelector:
    def __init__(self, tier: int = TOP, now_ms: int = 0, cfg: SelectConfig | None = None) -> None:
        self.cfg = cfg or SelectConfig()
        self.tier = tier
        self.pending: int | None = None
        self.hold_ms = self.cfg.up_hold_ms
        self.changed_ms = now_ms  # measure only frames sent after this
        self._pending_ms = 0
        self._calm_ms = now_ms  # last time the link was not good
        self._up_ms: int | None = None  # when the last up-step was granted

    @property
    def window_ms(self) -> int:
        """How far back the sample for `decide` should look (pass with `since_ms=changed_ms`)."""
        return self.cfg.window_ms[self.tier - 1]

    def _ask(self, tier: int, now_ms: int) -> int:
        self.pending, self._pending_ms = tier, now_ms
        return tier

    def decide(self, s: Sample, now_ms: int) -> int | None:
        """Feed a sample of frames sent since `changed_ms`; return a tier to ask for, or None."""
        cfg = self.cfg
        if self.pending is not None:
            if now_ms - self._pending_ms < cfg.answer_ms:
                return None
            self.pending = None
        if self._up_ms is not None and now_ms - self._up_ms >= cfg.probe_ms:
            self.hold_ms, self._up_ms = cfg.up_hold_ms, None  # the last up-step held
        v = verdict(s, cfg)
        if v in ("ok", "bad"):
            self._calm_ms = now_ms
        if v == "bad" and self.tier < BOTTOM and now_ms - self.changed_ms >= cfg.settle_ms:
            return self._ask(self.tier + 1, now_ms)
        if self.tier > TOP and now_ms - max(self.changed_ms, self._calm_ms) >= self.hold_ms:
            return self._ask(self.tier - 1, now_ms)
        return None

    def accepted(self, tier: int, now_ms: int) -> None:
        """The relay granted `tier` (also call it for a change made by hand)."""
        if (
            tier > self.tier
            and self._up_ms is not None
            and now_ms - self._up_ms < self.cfg.probe_ms
        ):
            self._back_off()
        self._up_ms = now_ms if tier < self.tier else None
        self.tier, self.pending = tier, None
        self.changed_ms = self._calm_ms = now_ms

    def busy(self, tier: int, now_ms: int) -> int | None:
        """The relay refused `tier`; return the next tier to ask for, or None to stay."""
        self.pending = None
        if tier < self.tier:  # no room to go up yet: try again after another hold
            self._calm_ms = now_ms
            return None
        below = tier + 1
        return self._ask(below, now_ms) if below <= BOTTOM else None

    def _back_off(self) -> None:
        self.hold_ms = min(self.hold_ms * 2, self.cfg.up_hold_max_ms)
