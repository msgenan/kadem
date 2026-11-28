"""Automatic tier selection with hysteresis: down fast, up slow, no flapping at the edge.

Pure logic on top of `measure.Sample` with an injected clock. The selector only proposes a tier;
the edge sends `tier_change` and reports the relay's answer back (`accepted` / `busy`), because
the relay's admission (contract 4.2) has the last word on going up.

- **Bad link:** on frames sent since the last change, a delay over the call's lowest that is high
  and not draining (a queue: the link is narrower than the tier), a queue that is building now
  (the newest deliveries `rise_ms` late and `rise_rel_ms` later than the window's median: caught
  within about a second of the narrowing, before the old tier fills the relay's queue and the next
  tier's first frames have to wait behind it, #145), or at least `tail_lost_bad` of
  the newest `TAIL` frames lost (loss heavy enough that a lower tier's sturdier frames are worth
  it). Moderate random loss is not a reason to go down: a lower tier does not reduce it, and a few
  dozen frames cannot tell 15 % from 25 % without flapping.
- **Down:** the link is bad and the last change is at least `settle_ms` old: ask for one tier lower
  at once. A refused down-step asks for the next tier below (tier 3 reserves nothing, so it is
  always free).
- **Up:** the link has been *good* (or silent: tier 3 and pauses send little or no audio) for
  `hold_ms` since the last change: ask for one tier higher. The relay refusing it (`tier_busy`)
  costs nothing, so the next try simply waits `hold_ms` again. An up-step counts as proven once
  the new tier has been good for `probe_ms`; stepping down before that means the try was premature
  and doubles `hold_ms` (up to `up_hold_max_ms`), a proven one resets it.
- Between *good* and *bad* there is a band where nothing happens; it also resets the up timer.
- **Wide step** (`wide_step`, the gateway's tier 1, contract 8.4): tier 1 has two rates, wide
  (16 kbps) above its floor (6 kbps, what admission reserves). The call starts wide; a mildly
  narrower link first narrows to the floor and only the next bad verdict asks for tier 2; a link
  that carries less than `floor_share` of the wide rate once a queue has started (`sharp`, from
  `Sample.carry`: a sharp drop) cannot carry the floor either, so it asks for tier 2 at once,
  without waiting for the bad verdict (the wide rate's bigger frames would make that come later).
  Up from the floor its own hold widens again; a widening still on probation goes back to the
  floor as soon as a queue starts under it, without waiting `settle_ms` (the wide rate fills the
  relay's queue fast, #170). These steps never reach the relay: the sender applies the new rate
  and calls `rate_applied`, and the measurement starts over then. The gateway narrows at the next
  frame and widens at the next pause between utterances.
  A sender that waits for a pause to narrow too (at most `rate_wait_ms`) leaves the selector
  watching only for a sharp drop meanwhile (then tier 2 at once), so frames still sent wide do
  not count against the floor; a pause that never comes lets tier 2 follow after the wait. A
  widening that waits can still be taken back by a bad verdict at once.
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
    tail_lost_bad: int = 30  # of the newest TAIL (100) frames: 30 %, or a total outage quickly
    loss_good: float = 0.15  # tail loss at most this to climb
    delay_bad_ms: float = 600.0
    delay_good_ms: float = 300.0
    drain_ms: float = (
        50.0  # delay falling faster than this: a queue draining, not a reason to go down
    )
    rise_ms: float = 250.0  # the newest deliveries this late ...
    rise_rel_ms: float = 100.0  # ... and this much later than the window's median: still rising
    settle_ms: int = 2000  # no down-step sooner than this after a change
    up_hold_ms: int = 6000  # good this long before trying one tier up
    up_hold_max_ms: int = 64000
    probe_ms: int = 10000  # an up-step is proven once the new tier is good this long
    answer_ms: int = 3000  # forget a request the relay never answered
    rate_wait_ms: int = 4000  # wait this long for a pause to apply a tier-1 rate step
    # A link carrying less than this share of the wide rate cannot carry the floor either
    # (6 / 12 kbps is ~0.52 of the payload, ~0.59 sealed): skip the floor, go straight to tier 2.
    floor_share: float = 0.55
    sharp_ms: float = 100.0  # ... once the newest deliveries wait this long (not just jitter)
    wide_hold_ms: int = 20000  # floor good this long before widening (hysteresis: > up_hold_ms)
    wide_hold_max_ms: int = 240_000  # x4 per failed widening, reset only by a proven one
    # After a narrowing, a link delivering this share of the send rate or more drains the queue;
    # under 1: a text frame among the newest `CARRY` deliveries moves `carry` by ~10 % (#170).
    drain_carry: float = 0.9
    widen_carry: float = 0.95  # an unproven widening that the link carries less of has failed


def verdict(s: Sample, cfg: SelectConfig) -> Verdict:
    if s.tail_lost >= cfg.tail_lost_bad:
        return "bad"
    if s.frames < cfg.min_frames:
        return "unknown"
    # A queue that is not draining after a step down; one delivery has no trend to tell.
    queued = s.delay_ms is not None and s.delay_ms >= cfg.delay_bad_ms
    if queued and s.trend_ms is not None and s.trend_ms > -cfg.drain_ms:
        return "bad"
    # A queue building now: the newest deliveries are late, and later than the window's median.
    recent, median = s.recent_ms, s.delay_ms
    late = recent is not None and recent >= cfg.rise_ms
    if late and median is not None and recent is not None and recent - median >= cfg.rise_rel_ms:
        return "bad"
    tail_loss = s.tail_lost / s.tail_frames if s.tail_frames else 0.0
    if tail_loss <= cfg.loss_good and (s.delay_ms is None or s.delay_ms <= cfg.delay_good_ms):
        return "good"
    return "ok"


def _queue_under(s: Sample, cfg: SelectConfig, share: float) -> bool:
    """A queue has started and the link carries under `share` of the send rate."""
    if s.carry is None or s.recent_ms is None:
        return False
    return s.carry < share and s.recent_ms >= cfg.sharp_ms


def _widening_queued(s: Sample, cfg: SelectConfig) -> bool:
    """Under a widening on probation: a queue has started, before `carry` has its deliveries."""
    if s.carry is None:
        return s.recent_ms is not None and s.recent_ms >= cfg.sharp_ms
    return _queue_under(s, cfg, cfg.widen_carry)


def sharp(s: Sample, cfg: SelectConfig) -> bool:
    """A sharp drop: the link carries under `floor_share` of the wide rate (the floor's share).

    The newest delivery's delay is enough here (`carry` already rules out jitter): on a narrow
    link wide frames arrive seldom, and waiting for `recent_ms` costs a decision tick (#170).
    """
    if s.carry is None or s.newest_ms is None:
        return False
    return s.carry < cfg.floor_share and s.newest_ms >= cfg.sharp_ms


class TierSelector:
    def __init__(
        self,
        tier: int = TOP,
        now_ms: int = 0,
        cfg: SelectConfig | None = None,
        *,
        wide_step: bool = False,
    ) -> None:
        self.cfg = cfg or SelectConfig()
        self.tier = tier
        self.wide_step = wide_step
        # Tier 1 at its wide rate; never without the step.
        self.wide = wide_step and tier == TOP
        self._rate_ms: int | None = None  # a rate step not yet applied by the sender, since then
        self.pending: int | None = None
        self.hold_ms = self.cfg.up_hold_ms
        self.changed_ms = now_ms  # measure only frames sent after this
        self._pending_ms = 0
        self._calm_ms = now_ms  # last time the link was not good
        self._up_ms: int | None = None  # when the last up-step was granted, until proven
        self.wide_hold_ms = self.cfg.wide_hold_ms
        self._widened_ms: int | None = None  # the last widening, until proven
        self._probe_queue = False  # on the floor after a narrowing: the wide queue still drains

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
        narrowing = self._rate_ms is not None and not self.wide
        if narrowing and now_ms - (self._rate_ms or 0) < cfg.rate_wait_ms:
            if sharp(s, cfg) and now_ms - self.changed_ms >= cfg.settle_ms:
                return self._ask(self.tier + 1, now_ms)  # the link fell further: floor won't fit
            return None  # frames still leave at the wide rate until the sender applies the floor
        v = verdict(s, cfg)
        if v in ("ok", "bad"):
            self._calm_ms = now_ms
        if v == "good" and self._up_ms is not None and now_ms - self._calm_ms >= cfg.probe_ms:
            self.hold_ms, self._up_ms = cfg.up_hold_ms, None  # the last up-step held
        if v == "good" and self._widened_ms is not None and now_ms - self._calm_ms >= cfg.probe_ms:
            self.wide_hold_ms, self._widened_ms = cfg.wide_hold_ms, None  # the widening held
        if v == "good":
            self._probe_queue = False
        settled = now_ms - self.changed_ms >= cfg.settle_ms
        # A widening not proven yet goes back to the floor it came from: that one fit.
        if self.wide and settled and self._widened_ms is None and sharp(s, cfg):
            return self._ask(self.tier + 1, now_ms)  # the floor would not fit either
        # After a narrowing the floor drains the queue the wide rate left: no step down while
        # the link delivers at least what is sent and nothing is lost.
        draining = self._probe_queue and s.carry is not None and s.carry >= cfg.drain_carry
        if v == "bad" and draining and s.tail_lost < cfg.tail_lost_bad:
            v = "ok"
        # A widening still on probation fails as soon as a queue starts building under it, without
        # waiting to settle: the floor it came from fit, and the wide queue grows fast (#170).
        if self.wide and self._widened_ms is not None and _widening_queued(s, cfg):
            self._step_rate(False, now_ms)
            return None
        if v == "bad" and self.tier < BOTTOM and settled:
            if self.wide:
                self._step_rate(False, now_ms)  # a mild narrowing: try the floor first
                return None
            return self._ask(self.tier + 1, now_ms)
        floor = self.wide_step and self.tier == TOP and not self.wide
        calm_ms = now_ms - max(self.changed_ms, self._calm_ms)
        if (self.tier > TOP or floor) and calm_ms >= (self.wide_hold_ms if floor else self.hold_ms):
            if floor:
                self._step_rate(True, now_ms)
                return None
            return self._ask(self.tier - 1, now_ms)
        return None

    def _step_rate(self, wide: bool, now_ms: int) -> None:
        """Move within tier 1 (no relay message); bookkept like a granted tier change."""
        if not wide and self._widened_ms is not None:  # narrowed before the widening was proven
            self.wide_hold_ms = min(self.wide_hold_ms * 4, self.cfg.wide_hold_max_ms)
        self._probe_queue = not wide
        self._widened_ms = now_ms if wide else None
        self.wide, self._rate_ms = wide, now_ms
        self.changed_ms = self._calm_ms = now_ms

    def rate_applied(self, now_ms: int) -> None:
        """The sender now encodes tier 1 at the rate `wide` names: measure from here."""
        if self._rate_ms is None:
            return
        self._rate_ms = None
        if self.tier == TOP:
            self.changed_ms = self._calm_ms = now_ms

    def accepted(self, tier: int, now_ms: int) -> None:
        """The relay granted `tier` (also call it for a change made by hand)."""
        if tier > self.tier and self._up_ms is not None:
            self._back_off()  # down again before the last up-step was proven
        self._up_ms = now_ms if tier < self.tier else None
        if tier != self.tier:  # into tier 1 at the floor rate; the wide step follows a hold
            self.wide, self._rate_ms = False, None
            self._widened_ms, self._probe_queue = None, False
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
