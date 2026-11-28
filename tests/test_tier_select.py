"""Measurement from acks and tier selection, unit-level and against the relay's own link model."""

from __future__ import annotations

import heapq
import itertools
import random

import pytest

from kadem.edge.measure import LinkMeter, Sample
from kadem.edge.tier_select import SelectConfig, TierSelector, verdict
from kadem.relay.link import Link, LinkConfig

CFG = SelectConfig()

# --- meter -----------------------------------------------------------------------------------


def test_goodput_loss_and_one_way_delay() -> None:
    m = LinkMeter(window_ms=1000)
    for seq in range(4):
        m.sent(seq, t_send_ms=seq * 100, nbytes=50)
    m.acked(0, True, t_deliver_ms=80, now_ms=80)
    m.acked(1, True, t_deliver_ms=200, now_ms=200)
    m.acked(2, False, t_deliver_ms=250, now_ms=250)
    m.acked(3, True, t_deliver_ms=420, now_ms=420)
    s = m.sample(now_ms=500)
    assert s.frames == 4 and s.delivered == 3
    assert s.loss == pytest.approx(0.25)
    assert s.goodput_kbps == pytest.approx(150 * 8 / 1000)
    assert s.delay_ms == 100  # median of 80, 100, 120: t_deliver - t_send, not a round trip
    assert s.trend_ms == pytest.approx(120 - 80)


def test_missing_ack_is_lost_after_the_timeout() -> None:
    m = LinkMeter(window_ms=5000, timeout_ms=2500)
    m.sent(1, 0, 40)
    assert m.sample(2000).frames == 0 and m.sample(2000).in_flight == 1
    s = m.sample(2500)
    assert (s.frames, s.loss, s.in_flight) == (1, 1.0, 0)
    m.acked(1, True, 2600, 2600)  # a late ack does not count twice
    assert m.sample(2700).frames == 1


def test_window_and_since_filter() -> None:
    m = LinkMeter(window_ms=1000)
    m.sent(1, 0, 40)
    m.acked(1, True, 100, 100)
    m.sent(2, 500, 40)
    m.acked(2, True, 600, 600)
    assert m.sample(700).frames == 2
    assert m.sample(700, since_ms=300).frames == 1
    assert m.sample(1200).frames == 1  # the first ack left the window
    assert m.sample(1700) == Sample()


def test_verdict_bands() -> None:
    def s(loss: float = 0.0, delay: float | None = 100.0, trend: float | None = 0.0) -> Sample:
        return Sample(
            frames=10, delivered=round(10 * (1 - loss)), loss=loss, delay_ms=delay, trend_ms=trend
        )

    assert verdict(Sample(frames=2), CFG) == "unknown"
    assert verdict(s(), CFG) == "good"
    assert verdict(s(loss=0.3), CFG) == "bad"
    assert verdict(Sample(frames=4, delivered=2, loss=0.5, delay_ms=90), CFG) == "ok"  # 2 drops
    assert verdict(s(delay=900), CFG) == "bad"
    assert verdict(s(delay=900, trend=-200), CFG) == "ok"  # queue draining after a step down
    assert verdict(s(loss=0.08), CFG) == "ok"
    assert verdict(s(delay=450), CFG) == "ok"


# --- selector alone ------------------------------------------------------------------------

BAD = Sample(frames=10, delivered=5, loss=0.5)
GOOD = Sample(frames=10, delivered=10, delay_ms=90, trend_ms=0)
SILENT = Sample()


def test_down_is_immediate_after_settling_but_up_waits() -> None:
    sel = TierSelector(1, now_ms=0)
    assert sel.decide(BAD, 1000) is None  # call just started: settle first
    assert sel.decide(BAD, 2000) == 2
    assert sel.decide(BAD, 2100) is None  # waiting for the relay's answer
    sel.accepted(2, 2200)
    assert sel.decide(GOOD, 2300 + CFG.up_hold_ms - 200) is None
    assert sel.decide(GOOD, 2200 + CFG.up_hold_ms) == 1


def test_refused_down_step_asks_for_the_next_tier_below() -> None:
    sel = TierSelector(1, now_ms=0)
    assert sel.decide(BAD, 5000) == 2
    assert sel.busy(2, 5050) == 3
    sel.accepted(3, 5100)
    assert sel.tier == 3 and sel.busy(3, 5200) is None


def test_silent_tier3_probes_up_and_admission_refusal_retries_later() -> None:
    sel = TierSelector(3, now_ms=0)
    assert sel.decide(SILENT, CFG.up_hold_ms - 1) is None
    assert sel.decide(SILENT, CFG.up_hold_ms) == 2
    assert sel.busy(2, CFG.up_hold_ms + 10) is None  # relay: no room yet
    t = CFG.up_hold_ms + 10
    assert sel.decide(SILENT, t + CFG.up_hold_ms - 1) is None
    assert sel.decide(SILENT, t + CFG.up_hold_ms) == 2


def test_premature_up_step_doubles_the_hold() -> None:
    sel = TierSelector(2, now_ms=0)
    assert sel.decide(GOOD, CFG.up_hold_ms) == 1
    sel.accepted(1, CFG.up_hold_ms)
    t = CFG.up_hold_ms + CFG.settle_ms
    assert sel.decide(BAD, t) == 2
    sel.accepted(2, t)
    assert sel.hold_ms == 2 * CFG.up_hold_ms
    assert sel.decide(GOOD, t + CFG.up_hold_ms) is None
    assert sel.decide(GOOD, t + 2 * CFG.up_hold_ms) == 1
    sel.accepted(1, t + 2 * CFG.up_hold_ms)
    sel.decide(GOOD, t + 2 * CFG.up_hold_ms + CFG.probe_ms)  # this one held
    assert sel.hold_ms == CFG.up_hold_ms


def test_middle_band_resets_the_up_timer() -> None:
    sel = TierSelector(2, now_ms=0)
    middling = Sample(frames=10, delivered=9, loss=0.08, delay_ms=100, trend_ms=0)
    assert sel.decide(middling, CFG.up_hold_ms) is None
    assert sel.decide(GOOD, CFG.up_hold_ms + 100) is None
    assert sel.decide(GOOD, 2 * CFG.up_hold_ms) == 1


def test_unanswered_request_is_forgotten() -> None:
    sel = TierSelector(1, now_ms=0)
    assert sel.decide(BAD, 3000) == 2
    assert sel.decide(BAD, 3000 + CFG.answer_ms - 1) is None
    assert sel.decide(BAD, 3000 + CFG.answer_ms) == 2


# --- against the relay's link model ------------------------------------------------------------

AUDIO = {1: (60, 48), 2: (320, 45)}  # tier -> (ms per frame, payload bytes): 6.4 / 1.125 kbps
TEXT_EVERY_MS, TEXT_BYTES = 4000, 40
TICK_MS = 20
DECIDE_MS = 250


class Call:
    """One caller on a relay link: frames at the tier's rate, acks at the link's outcome time,
    admission on every tier change, the selector asked four times a second."""

    def __init__(self, kbps: float = 64.0, loss_pct: float = 0.0, seed: int = 7) -> None:
        self.link = Link(LinkConfig(link_kbps=kbps, loss_pct=loss_pct), random.Random(seed))
        assert self.link.try_reserve("c", 1)
        self.meter = LinkMeter()
        self.sel = TierSelector(1, 0)
        self.now = self.seq = 0
        self.acks: list[tuple[int, int, bool]] = []
        self.next_audio = self.next_text = 0
        self.changes: list[tuple[int, int]] = []

    @property
    def tier(self) -> int:
        return self.sel.tier

    def _send(self, nbytes: int) -> None:
        self.seq += 1
        self.meter.sent(self.seq, self.now, nbytes)
        out = self.link.send(self.now, nbytes)
        heapq.heappush(self.acks, (max(out.t_ms, self.now), self.seq, out.delivered))

    def _ask(self, tier: int | None) -> None:
        while tier is not None:
            if self.link.try_reserve("c", tier):
                self.sel.accepted(tier, self.now)
                self.changes.append((self.now, tier))
                return
            tier = self.sel.busy(tier, self.now)

    def run(self, until_ms: int) -> None:
        while self.now < until_ms:
            self.now += TICK_MS
            while self.acks and self.acks[0][0] <= self.now:
                t_ms, seq, delivered = heapq.heappop(self.acks)
                self.meter.acked(seq, delivered, t_ms, self.now)
            if self.tier in AUDIO and self.now >= self.next_audio:
                every, nbytes = AUDIO[self.tier]
                self._send(nbytes)
                self.next_audio = self.now + every
            if self.now >= self.next_text:
                self._send(TEXT_BYTES)
                self.next_text = self.now + TEXT_EVERY_MS
            if self.now % DECIDE_MS == 0:
                sample = self.meter.sample(self.now, self.sel.changed_ms, self.sel.window_ms)
                self._ask(self.sel.decide(sample, self.now))

    def set_kbps(self, kbps: float) -> None:
        self.link.update(self.now, link_kbps=kbps)


def test_narrowing_link_steps_1_2_3_fast_and_without_skipping() -> None:
    call = Call()
    call.run(5000)
    assert call.changes == []
    call.set_kbps(3.0)  # tier 1 (6.4 kbps) no longer fits, tier 2 (1.1) does
    call.run(9000)
    assert call.changes and call.changes[0][1] == 2 and call.changes[0][0] <= 8000
    call.run(30_000)
    assert call.tier == 2 and [t for _, t in call.changes] == [2]  # no cascade while draining
    call.set_kbps(0.8)
    call.run(34_000)
    assert call.tier == 3


def test_link_recovers_and_tiers_climb_back_after_the_hold() -> None:
    call = Call()
    call.run(5000)
    call.set_kbps(0.8)
    call.run(20_000)
    assert call.tier == 3
    call.set_kbps(64.0)
    restored = call.now
    call.run(restored + CFG.up_hold_ms - 500)
    # Tier 3 sends no audio to measure, so it keeps probing; admission refuses until the link is
    # back, then tier 2 must hold `up_hold_ms` on its own measurements before tier 1.
    call.run(restored + 2 * CFG.up_hold_ms + 1000)
    assert call.tier == 1
    (to2, t2), (to1, t1) = [(tier, t) for t, tier in call.changes if t > restored]
    assert (to2, to1) == (2, 1)
    assert t2 - restored <= CFG.up_hold_ms + DECIDE_MS
    assert t1 - t2 >= CFG.up_hold_ms


@pytest.mark.parametrize("kbps", [6.0, 6.8])
def test_no_flapping_at_the_capacity_boundary(kbps: float) -> None:
    call = Call()
    call.run(3000)
    call.set_kbps(kbps)
    call.run(120_000)
    assert len(call.changes) <= 1  # at most the one step down, then it stays


def test_noisy_link_inside_the_band_stays_put() -> None:
    call = Call(kbps=64.0, loss_pct=5.0)
    call.run(120_000)
    assert len(call.changes) <= 2


def test_lossy_link_backs_off_its_up_probes() -> None:
    call = Call(kbps=64.0, loss_pct=30.0)
    call.run(240_000)
    assert call.tier in (2, 3)
    ups = [b[0] for a, b in itertools.pairwise(call.changes) if b[1] < a[1]]
    gaps = [b - a for a, b in itertools.pairwise(ups)]
    assert len(gaps) >= 2 and gaps == sorted(gaps)  # up tries get rarer instead of flapping
    assert gaps[-1] >= CFG.up_hold_max_ms


@pytest.mark.xfail(reason="#49 review: 10 % random loss flaps 1/2/3 (tier 3 probes blind)")
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_random_loss_inside_the_band_does_not_flap(seed: int) -> None:
    # 10 % loss sits between loss_good (3 %) and loss_bad (20 %) and the link has room for tier 1.
    # Stepping down does not reduce random loss, so the call should settle instead of cycling.
    call = Call(kbps=64.0, loss_pct=10.0, seed=seed)
    call.run(180_000)
    assert len(call.changes) <= 4
