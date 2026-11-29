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
  Tier 1 sends in pauses too (#176), but its silent frames are small (about 3 kbps at either
  rate), so a link narrower than the floor carries them without a queue and looks good: calm
  in silence proves nothing about the wide rate (#184, a 4 kbps link widened in a pause and
  reached tier 2 only at the next utterance, after the narrowing's settle). Tier 1 therefore
  widens only on a *busy* good measurement (`goodput_kbps` at least `busy_kbps`: the floor
  carrying speech) and once the calm since the last change has held `wide_busy_ms` of them; a
  widening is proven only by `wide_busy_ms` of busy good time at the wide rate too.
  A sender that waits for a pause to narrow too (at most `rate_wait_ms`) leaves the selector
  watching only for a sharp drop meanwhile (then tier 2 at once), so frames still sent wide do
  not count against the floor; a pause that never comes lets tier 2 follow after the wait. A
  widening that waits can still be taken back by a bad verdict at once.
- **Codebook step** (`mimi_wide_kbps`, the gateway's tier 2, contract 8.4, #174): tier 2 has the
  same two steps, 16 Mimi codebooks (wide, `mimi_wide_kbps` on the wire) above 8 (the floor
  admission reserves), with the same rules: a bad verdict narrows to 8 and only the next one asks
  for tier 3, a sharp drop skips the floor (also told by acks a queue holds back, `held_kbps`), the
  floor widens after `wide_hold_ms`. A step down from tier 1 lands wide only when tier 1's last
  measurement shows the link carrying the wide rate with `wide_margin` to spare (`link_kbps`,
  deliveries that queued only), else on the floor; a climb from tier 3 lands on the floor. The
  sender narrows at the next payload and widens at a pause. The up-step to tier 1 keeps its own
  `hold_ms`; a refused one (admission) does not reset the widening's hold, which only the link's
  own verdicts do.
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
    # ... in tier 2 for this long at most, and only while nothing is lost: a floor the link barely
    # carries keeps `carry` near 1 without draining anything (1.6 kbps sealed, #174). Tier 1 has
    # a text frame per 75 audio frames and drains a 6.8 kbps link's queue for longer.
    drain_max_ms: int = 6000
    widen_carry: float = 0.95  # an unproven widening that the link carries less of has failed
    # Down into tier 2 wide only if the link carried this much more than the wide rate (#174).
    wide_margin: float = 1.15
    # Tier 1 carrying speech: the floor sends 6.4 kbps in speech, ~2.8 in silence (16 kbps: 3.2).
    busy_kbps: float = 5.0
    wide_busy_ms: int = 4000  # busy good time a tier-1 widening needs before it, and to be proven
    # Tier 2 at 16 codebooks narrows only on a queue longer than this over the sample's lowest
    # delay: 200 ms of delivery jitter plus a wide frame's own time on a 4 kbps link stays under it
    # (#187: the b-a leg narrowed 12 s and 1.5 s after widening on a 5 kbps link).
    k2_queue_ms: float = 450.0
    busy_tick_ms: int = 1000  # a gap between decisions longer than this counts as this much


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


def _queue_under(s: Sample, cfg: SelectConfig, share: float, low: float = 0.0) -> bool:
    """A queue has started and the link carries under `share` of the send rate.

    With `low` (the sample's `low_ms`, tier 2's wide step only) the queue is the newest deliveries'
    delay over the sample's lowest: a big frame's own time on a narrow link (tier 2 at 16
    codebooks, #174) is not one.
    """
    if s.carry is None or s.recent_ms is None:
        return False
    return s.carry < share and s.recent_ms - low >= cfg.sharp_ms


def _widening_queued(s: Sample, cfg: SelectConfig, low: float = 0.0) -> bool:
    """Under a widening on probation: a queue has started, before `carry` has its deliveries (#170).

    Tier 2 sends three frames a second, so `carry` takes almost 3 s to have its eight (#174).
    """
    if s.carry is None:
        return s.recent_ms is not None and s.recent_ms - low >= cfg.sharp_ms
    return _queue_under(s, cfg, cfg.widen_carry, low)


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
        mimi_wide_kbps: float | None = None,
    ) -> None:
        self.cfg = cfg or SelectConfig()
        self.tier = tier
        self.wide_step = wide_step
        self.mimi_wide_kbps = mimi_wide_kbps
        # The tier at its wide step (tier 1's rate, tier 2's codebooks); never without the step.
        # A call starts wide in tier 1; a dial redone lower starts on the floor.
        self.wide = tier == TOP and wide_step
        self._link_kbps: float | None = None  # the link's rate behind a queue, last decision
        self._rate_ms: int | None = None  # a rate step not yet applied by the sender, since then
        self.pending: int | None = None
        self.hold_ms = self.cfg.up_hold_ms
        self.changed_ms = now_ms  # measure only frames sent after this
        self._pending_ms = 0
        self._calm_ms = now_ms  # last time the link was not good
        self._refused_ms = now_ms  # last up-step the relay refused (admission)
        self._up_ms: int | None = None  # when the last up-step was granted, until proven
        self.wide_hold_ms = self.cfg.wide_hold_ms
        self._widened_ms: int | None = None  # the last widening, until proven
        self._probe_queue = False  # on the floor after a narrowing: the wide queue still drains
        self._busy_ms = 0  # busy good time in tier 1 since `_busy_calm_ms` (#184)
        self._busy_calm_ms = now_ms
        self._decided_ms = now_ms

    def has_step(self, tier: int) -> bool:
        """`tier` has a wide step above its floor."""
        return (tier == 1 and self.wide_step) or (tier == 2 and self.mimi_wide_kbps is not None)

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
        self._link_kbps = s.link_kbps
        narrowing = self._rate_ms is not None and not self.wide
        if narrowing and now_ms - (self._rate_ms or 0) < cfg.rate_wait_ms:
            if sharp(s, cfg) and now_ms - self.changed_ms >= cfg.settle_ms:
                return self._ask(self.tier + 1, now_ms)  # the link fell further: floor won't fit
            return None  # frames still leave at the wide rate until the sender applies the floor
        v = verdict(s, cfg)
        if v in ("ok", "bad"):
            self._calm_ms = now_ms
        busy = self._count_busy(s, v, now_ms)
        if v == "good" and self._up_ms is not None and now_ms - self._calm_ms >= cfg.probe_ms:
            self.hold_ms, self._up_ms = cfg.up_hold_ms, None  # the last up-step held
        if (
            v == "good"
            and self._widened_ms is not None
            and now_ms - self._calm_ms >= cfg.probe_ms
            and self._busy_enough()
        ):
            self.wide_hold_ms, self._widened_ms = cfg.wide_hold_ms, None  # the widening held
        if v == "good":
            self._probe_queue = False
        settled = now_ms - self.changed_ms >= cfg.settle_ms
        # A widening not proven yet goes back to the floor it came from: that one fit.
        if self.wide and settled and self._widened_ms is None and self._sharp(s):
            return self._ask(self.tier + 1, now_ms)  # the floor would not fit either
        # After a narrowing the floor drains the queue the wide rate left: no step down while
        # the link delivers at least what is sent (or, before `carry` has its deliveries, the
        # delay falls) and nothing is lost; in tier 2 for `drain_max_ms` at most and loss-free.
        if s.carry is None:  # tier 2 only: tier 1 has `carry` soon enough (#174)
            falling = self.tier == 2 and s.trend_ms is not None and s.trend_ms < 0
        else:
            falling = s.carry >= cfg.drain_carry
        draining = self._probe_queue and falling and s.tail_lost < cfg.tail_lost_bad
        if self.tier == 2 and (s.tail_lost or now_ms - self.changed_ms >= cfg.drain_max_ms):
            draining = False
        if v == "bad" and draining:
            v = "ok"
        if v == "bad" and self.tier == 2 and self.wide and not self._k2_queued(s):
            v = "ok"  # jitter on a link that carries 16 codebooks, not a queue (#187)
        # A widening still on probation fails as soon as a queue starts building under it, without
        # waiting to settle: the floor it came from fit, and the wide queue grows fast (#170).
        if self.wide and self._widened_ms is not None and self._widening_failed(s):
            self._step_rate(False, now_ms)
            return None
        if v == "bad" and self.tier < BOTTOM and settled:
            if self.wide:
                self._step_rate(False, now_ms)  # a mild narrowing: try the floor first
                return None
            return self._ask(self.tier + 1, now_ms)
        calm_ms = now_ms - max(self.changed_ms, self._calm_ms)
        if self.tier > TOP and now_ms - max(self._refused_ms, self.changed_ms, self._calm_ms) >= (
            self.hold_ms
        ):
            return self._ask(self.tier - 1, now_ms)
        proof = self.tier != 1 or (busy and self._busy_enough())  # tier 1: carrying speech now
        if self.has_step(self.tier) and not self.wide and calm_ms >= self.wide_hold_ms and proof:
            self._step_rate(True, now_ms)
        return None

    def _count_busy(self, s: Sample, v: Verdict, now_ms: int) -> bool:
        """This decision is a busy good one in tier 1; add it to the busy time of the calm."""
        if self._busy_calm_ms != self._calm_ms:  # the calm restarted: so does its busy time
            self._busy_calm_ms, self._busy_ms = self._calm_ms, 0
        busy = self.tier == 1 and v == "good" and s.goodput_kbps >= self.cfg.busy_kbps
        if busy:
            self._busy_ms += min(now_ms - self._decided_ms, self.cfg.busy_tick_ms)
        self._decided_ms = now_ms
        return busy

    def _busy_enough(self) -> bool:
        """Tier 1's calm has held `wide_busy_ms` of busy good time (other tiers: always)."""
        return self.tier != 1 or self._busy_ms >= self.cfg.wide_busy_ms

    def _sharp(self, s: Sample) -> bool:
        """`sharp`, or in tier 2 a queue under which the link carries less than the floor's share
        of the wide rate (tier 2's few frames give `carry` too late, #174). The rate is
        `link_kbps` once frames queue: right after a drop `rate_kbps` still mixes in deliveries
        spaced by the send rate from before it, and in silence `rate_kbps` tells nothing."""
        if sharp(s, self.cfg):
            return True
        need = self.mimi_wide_kbps if self.tier == 2 else None
        if need is None:
            return False
        # Acks held back so long that the link cannot carry the floor: before any delivery shows
        # the queue (a 105-byte frame takes a second at 0.8 kbps).
        if s.held_kbps is not None and s.held_kbps < self.cfg.floor_share * need:
            return True
        # Only deliveries that queued behind each other tell the link's rate: in tier 2 the newest
        # ones can span the end of a talk spurt (nothing is sent in silence) with a small text
        # frame after it, which sets `low_ms` and makes `rate_kbps` the silence's, not the
        # link's (#187: a 4 kbps link at 16 codebooks went to tier 3 as an utterance ended).
        rate = s.link_kbps
        if rate is None or s.recent_ms is None:
            return False
        queued = s.recent_ms - (s.low_ms or 0.0) >= self.cfg.sharp_ms
        return queued and rate < self.cfg.floor_share * need

    def _widening_failed(self, s: Sample) -> bool:
        """`_widening_queued`; in tier 2 only if the link also delivers less than the wide rate.

        A small text frame between two 89-byte audio frames sets `low_ms` and makes `carry`
        jump, so on its own the delay pattern of a link that carries tier 2 wide looks like a queue.
        Wide frames that queue behind each other show the link's own rate (`link_kbps`) from two
        deliveries: under the wide rate the widening has failed, before the delay pattern says so.
        """
        need = self.mimi_wide_kbps if self.tier == 2 else None
        if need is not None and not self._k2_queued(s):
            return False  # delivery jitter fakes both `link_kbps` and the delay pattern (#187)
        if need is not None and s.link_kbps is not None and s.link_kbps < need:
            return True
        if not _widening_queued(s, self.cfg, (s.low_ms or 0.0) if need is not None else 0.0):
            return False
        if need is None or s.rate_kbps is None:
            return True
        return s.rate_kbps < self.cfg.widen_carry * need

    def _k2_queued(self, s: Sample) -> bool:
        """Tier 2: a queue that a link narrower than the wide step builds, not delivery jitter.

        Jitter of 100-200 ms (a gateway's uplink) spaces deliveries like a queue and lifts the
        newest ones over the median, so neither `link_kbps` nor the rise of `verdict` tells a queue
        from it (#183, #187). A real one keeps growing past the jitter: the newest deliveries wait
        `k2_queue_ms` over the sample's lowest, the median waits `delay_bad_ms`, acks are held
        back under the wide rate, or the tail loses frames.
        """
        cfg, need = self.cfg, self.mimi_wide_kbps
        if s.tail_lost >= cfg.tail_lost_bad:
            return True
        if need is not None and s.held_kbps is not None and s.held_kbps < need:
            return True
        if s.delay_ms is not None and s.delay_ms >= cfg.delay_bad_ms:
            return True
        return s.recent_ms is not None and s.recent_ms - (s.low_ms or 0.0) >= cfg.k2_queue_ms

    def _step_rate(self, wide: bool, now_ms: int) -> None:
        """Move within the tier (no relay message); bookkept like a granted tier change."""
        if not wide and self._widened_ms is not None:  # narrowed before the widening was proven
            self.wide_hold_ms = min(self.wide_hold_ms * 4, self.cfg.wide_hold_max_ms)
        self._probe_queue = not wide
        self._widened_ms = now_ms if wide else None
        self.wide, self._rate_ms = wide, now_ms
        self.changed_ms = self._calm_ms = now_ms

    def rate_applied(self, now_ms: int) -> None:
        """The sender now encodes the tier at the step `wide` names: measure from here."""
        if self._rate_ms is None:
            return
        self._rate_ms = None
        if self.has_step(self.tier):
            self.changed_ms = self._calm_ms = now_ms

    def accepted(self, tier: int, now_ms: int) -> None:
        """The relay granted `tier` (also call it for a change made by hand)."""
        if tier > self.tier and self._up_ms is not None:
            self._back_off()  # down again before the last up-step was proven
        self._up_ms = now_ms if tier < self.tier else None
        if tier != self.tier:  # up: at the floor, the wide step follows a hold
            self.wide = tier > self.tier and self._carries_wide(tier)
            self._rate_ms, self._widened_ms, self._probe_queue = None, None, False
            self._link_kbps = None
        self.tier, self.pending = tier, None
        self.changed_ms = self._calm_ms = now_ms

    def _carries_wide(self, tier: int) -> bool:
        """The last measurement showed the link carrying `tier`'s wide step, with the margin."""
        need = self.mimi_wide_kbps if tier == 2 else None
        rate = self._link_kbps
        return need is not None and rate is not None and rate >= self.cfg.wide_margin * need

    def busy(self, tier: int, now_ms: int) -> int | None:
        """The relay refused `tier`; return the next tier to ask for, or None to stay."""
        self.pending = None
        if tier < self.tier:  # no room to go up yet: try again after another hold
            self._refused_ms = now_ms
            # Without tier 2's step a refusal also restarts the calm, as before #174 (it delays
            # proving the last up-step); with it, the tier-2 floor's widening must not wait on it.
            if self.mimi_wide_kbps is None:
                self._calm_ms = now_ms
            return None
        below = tier + 1
        return self._ask(below, now_ms) if below <= BOTTOM else None

    def _back_off(self) -> None:
        self.hold_ms = min(self.hold_ms * 2, self.cfg.up_hold_max_ms)
