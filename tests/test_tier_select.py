"""Measurement from acks and tier selection, unit-level and against the relay's own link model."""

from __future__ import annotations

import dataclasses
import heapq
import itertools
import random
from typing import Any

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
    # t_deliver - t_send (not a round trip) is 80, 100, 120: median 100 over the lowest, 80
    assert s.delay_ms == 20
    assert s.trend_ms == pytest.approx(120 - 80)
    assert (s.tail_frames, s.tail_lost) == (4, 1)


def test_stale_drops_after_a_step_down_are_not_loss() -> None:
    # #177: after 1 -> 2 the relay drops the queued tier-1 audio on purpose (delivered:false).
    m = LinkMeter(window_ms=1000)
    for seq in range(4):
        m.sent(seq, t_send_ms=seq * 10, nbytes=50, audio_tier=1)
    m.acked(0, True, t_deliver_ms=50, now_ms=50, tier=1)
    for seq in (1, 2, 3):  # the step down to tier 2 was accepted: stale drops
        m.acked(seq, False, t_deliver_ms=60, now_ms=60, tier=2)
    m.sent(4, t_send_ms=70, nbytes=20, audio_tier=2)
    m.acked(4, True, t_deliver_ms=100, now_ms=100, tier=2)
    s = m.sample(now_ms=200)
    assert s.frames == 2 and s.delivered == 2
    assert s.loss == 0


def test_real_loss_still_counts_in_the_new_tier_and_for_text() -> None:
    m = LinkMeter(window_ms=1000)
    m.sent(0, t_send_ms=0, nbytes=20, audio_tier=2)  # audio of the current tier
    m.sent(1, t_send_ms=10, nbytes=30)  # a text frame (no audio tier)
    m.sent(2, t_send_ms=20, nbytes=20, audio_tier=2)
    m.acked(0, False, t_deliver_ms=40, now_ms=40, tier=2)
    m.acked(1, False, t_deliver_ms=50, now_ms=50, tier=3)
    m.acked(2, True, t_deliver_ms=60, now_ms=60, tier=2)
    s = m.sample(now_ms=200)
    assert s.frames == 3 and s.delivered == 1


@pytest.mark.parametrize("offset_ms", [-5000, 0, 5000])
def test_delay_is_relative_so_a_clock_offset_cancels(offset_ms: int) -> None:
    # t_send is the edge's clock, t_deliver the relay's: the offset is in every raw delay.
    m = LinkMeter()
    for seq, (t_send, delay) in enumerate([(0, 90), (100, 80), (200, 700), (300, 900)]):
        m.sent(seq, t_send, 40)
        m.acked(seq, True, t_send + delay + offset_ms, now_ms=t_send + delay)
    s = m.sample(1300)
    assert s.delay_ms == pytest.approx((90 + 700) / 2 - 80)
    assert s.trend_ms == pytest.approx((700 + 900) / 2 - (90 + 80) / 2)


def test_carry_is_the_share_of_the_send_rate_the_link_delivers() -> None:
    m = LinkMeter()
    for seq in range(10):  # every 60 ms, delivered every 240 ms behind a queue: a quarter
        m.sent(seq, seq * 60, 93)
        m.acked(seq, True, 1000 + seq * 240, 1000 + seq * 240)
    assert m.sample(4000).carry == pytest.approx(0.25)
    keep_up = LinkMeter()
    for seq in range(10):
        keep_up.sent(seq, seq * 60, 48)
        keep_up.acked(seq, True, seq * 60 + 20, seq * 60 + 20)
    assert keep_up.sample(1000).carry == pytest.approx(1.0)
    assert LinkMeter().sample(0).carry is None


def test_rate_is_what_the_link_delivers_behind_a_queue_from_two_deliveries() -> None:
    m = LinkMeter()
    m.sent(0, 0, 89)
    m.acked(0, True, 300, 300)
    assert m.sample(400).rate_kbps is None  # one delivery has no span
    m.sent(1, 320, 89)
    m.acked(1, True, 300 + 356, 700)  # 89 B behind the first on a 2 kbps link
    s = m.sample(800)
    assert s.rate_kbps == pytest.approx(2.0)
    assert s.carry is None  # far fewer deliveries than `carry` needs
    keep_up = LinkMeter()
    for seq in range(6):  # 45 B every 320 ms, no queue: the send rate, under the link's
        keep_up.sent(seq, seq * 320, 45)
        keep_up.acked(seq, True, seq * 320 + 20, seq * 320 + 20)
    assert keep_up.sample(2000).rate_kbps == pytest.approx(45 * 8 / 320)


def test_link_rate_counts_only_deliveries_that_queued_behind_the_one_before() -> None:
    m = LinkMeter()
    for seq in range(3):  # 123 B every 60 ms on a 64 kbps link: no queue
        m.sent(seq, seq * 60, 123)
        m.acked(seq, True, seq * 60 + 25, seq * 60 + 25)
    assert m.sample(200).link_kbps is None and m.sample(200).rate_kbps is not None
    # The link falls to 1.6 kbps: each 123 B frame takes 615 ms, and the next one waits behind it.
    for seq, t_deliver in [(3, 180 + 615), (4, 180 + 2 * 615)]:
        m.sent(seq, seq * 60, 123)
        m.acked(seq, True, t_deliver, t_deliver)
    s = m.sample(1500)
    assert s.rate_kbps is not None and s.rate_kbps > 2.0  # mixed with the frames before the drop
    assert s.link_kbps == pytest.approx(1.6)  # only seq 3 -> 4 queued: 123 B in 615 ms


def test_held_acks_bound_the_link_rate_before_any_delivery_shows_the_queue() -> None:
    m = LinkMeter()
    m.sent(0, 0, 105)  # 105 B at 4 kbps: acked after 210 ms on the wire and 30 ms of latency
    m.acked(0, True, 240, 240)
    m.sent(1, 300, 105)
    m.sent(2, 300, 40)  # a text frame sent in the same millisecond waits behind the audio
    m.acked(1, True, 300 + 240, 300 + 240)
    s = m.sample(300 + 330)  # the text frame: 90 ms past its time, but behind 105 B
    assert s.held_kbps == pytest.approx((105 + 40) * 8 / (330 - 240))
    m.acked(2, True, 300 + 330, 300 + 330)
    m.sent(3, 1000, 105)  # the link falls to 0.8 kbps: no ack for a second
    assert m.sample(2000).held_kbps == pytest.approx(105 * 8 / (1000 - 240))
    # The newest deliveries still tell the link before the drop (the text frame behind the audio).
    assert m.sample(2000).link_kbps == pytest.approx(40 * 8 / 90)


def test_low_is_the_frame_time_on_the_wire_not_a_queue() -> None:
    m = LinkMeter()
    m.sent(0, 0, 48)  # tier 1 on a wide link: the call's lowest delay
    m.acked(0, True, 10, 10)
    for seq in range(1, 4):  # 89 B at 3 kbps: 237 ms each on the wire, no queue
        t = seq * 320
        m.sent(seq, t, 89)
        m.acked(seq, True, t + 247, t + 247)
    s = m.sample(1300, since_ms=320)
    assert s.recent_ms == pytest.approx(237) and s.low_ms == pytest.approx(237)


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
    def s(lost: int = 0, delay: float | None = 100.0, trend: float | None = 0.0) -> Sample:
        return Sample(frames=10, delivered=10, delay_ms=delay, trend_ms=trend, tail_frames=100,
                      tail_lost=lost)  # fmt: skip

    assert verdict(Sample(frames=2), CFG) == "unknown"
    assert verdict(s(), CFG) == "good"
    assert verdict(s(lost=15), CFG) == "good"  # 15 % random loss: climbing is fine
    assert verdict(s(lost=20), CFG) == "ok"  # 20 %: stay where you are
    assert verdict(s(lost=30), CFG) == "bad"  # 30 %
    assert verdict(Sample(frames=4, delivered=2, loss=0.5, tail_frames=4, tail_lost=2), CFG) == "ok"
    assert verdict(Sample(tail_frames=30, tail_lost=30), CFG) == "bad"  # outage: no acks at all
    assert verdict(s(delay=900), CFG) == "bad"
    assert verdict(s(delay=900, trend=-200), CFG) == "ok"  # queue draining after a step down
    one = Sample(frames=3, delivered=1, loss=2 / 3, delay_ms=900, tail_frames=3, tail_lost=2)
    assert verdict(one, CFG) == "ok"  # one delivery: building or draining is unknown
    assert verdict(s(delay=450), CFG) == "ok"


def test_a_queue_building_now_is_bad_before_the_median_moves() -> None:
    def s(median: float, recent: float) -> Sample:
        return Sample(frames=30, delivered=30, delay_ms=median, recent_ms=recent, trend_ms=40.0,
                      tail_frames=100)  # fmt: skip

    assert verdict(s(median=10, recent=300), CFG) == "bad"  # the newest frames already wait
    assert verdict(s(median=10, recent=200), CFG) == "good"  # under `rise_ms`: jitter
    assert verdict(s(median=250, recent=300), CFG) != "bad"  # steady: late, not rising
    m = LinkMeter()
    for seq, delay in enumerate([80, 80, 80, 80, 380, 400, 420]):  # three late at the end
        m.sent(seq, seq * 60, 48)
        m.acked(seq, True, seq * 60 + delay, seq * 60 + delay)
    sample = m.sample(1000)
    assert sample.recent_ms == 320 and sample.delay_ms == 0  # newest three over the lowest


# --- selector alone ------------------------------------------------------------------------

BAD = Sample(frames=30, delivered=0, loss=1.0, tail_frames=30, tail_lost=30)
GOOD = Sample(frames=10, delivered=10, goodput_kbps=6.4, delay_ms=90, trend_ms=0, tail_frames=100)
SILENT = Sample()


def calm(sel: TierSelector, s: Sample, t0: int, t1: int) -> int | None:
    """Decide on `s` every 250 ms after `t0` up to `t1`, as the gateway ticks; the last answer.

    Tier 1 counts busy time between decisions (#184), so a widening needs the ticks.
    """
    out = None
    for t in [*range(t0 + 250, t1, 250), t1]:
        out = sel.decide(s, t)
    return out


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
    middling = Sample(frames=10, delivered=10, delay_ms=400, trend_ms=0, tail_frames=100)
    assert sel.decide(middling, CFG.up_hold_ms) is None
    assert sel.decide(GOOD, CFG.up_hold_ms + 100) is None
    assert sel.decide(GOOD, 2 * CFG.up_hold_ms) == 1


def test_unanswered_request_is_forgotten() -> None:
    sel = TierSelector(1, now_ms=0)
    assert sel.decide(BAD, 3000) == 2
    assert sel.decide(BAD, 3000 + CFG.answer_ms - 1) is None
    assert sel.decide(BAD, 3000 + CFG.answer_ms) == 2


# --- tier 1's wide step (gateway, contract 8.4) -------------------------------------------------


def test_wide_step_narrows_first_and_waits_for_the_pause() -> None:
    sel = TierSelector(1, now_ms=0, wide_step=True)
    assert sel.wide
    assert sel.decide(BAD, 2000) is None and not sel.wide  # 12 -> 6 inside tier 1, no relay
    assert sel.changed_ms == 2000
    # Still sending 12 kbps until a pause: those frames do not count against 6.
    assert sel.decide(BAD, 2000 + CFG.rate_wait_ms - 1) is None
    sel.rate_applied(3000)
    assert sel.changed_ms == 3000
    assert sel.decide(BAD, 3000 + CFG.settle_ms - 1) is None  # settle on the floor rate
    assert sel.decide(BAD, 3000 + CFG.settle_ms) == 2  # the next bad verdict: tier 2


def test_a_narrowing_without_a_pause_lets_tier2_follow_after_the_wait() -> None:
    sel = TierSelector(1, now_ms=0, wide_step=True)
    assert sel.decide(BAD, 2000) is None and not sel.wide
    assert sel.decide(BAD, 2000 + CFG.rate_wait_ms) == 2  # the talker never paused
    sel.accepted(2, 2000 + CFG.rate_wait_ms + 50)
    assert sel.tier == 2 and not sel.wide
    sel.rate_applied(2000 + CFG.rate_wait_ms + 100)  # tier 1's encoder is gone: nothing to measure
    assert sel.changed_ms == 2000 + CFG.rate_wait_ms + 50


def test_floor_widens_after_the_hold_and_a_failed_widening_backs_off() -> None:
    sel = TierSelector(2, now_ms=0, wide_step=True)
    assert sel.decide(GOOD, CFG.up_hold_ms) == 1
    sel.accepted(1, CFG.up_hold_ms)
    assert not sel.wide  # up from tier 2: the floor first
    t = CFG.up_hold_ms
    assert calm(sel, GOOD, t, t + CFG.wide_hold_ms - 1) is None and not sel.wide
    assert sel.decide(GOOD, t + CFG.wide_hold_ms) is None and sel.wide  # widen, no relay message
    t += CFG.wide_hold_ms
    sel.rate_applied(t + 100)
    # A widening waiting for its pause can be taken back at once (the floor is still on the wire);
    # the widening was not proven yet, so its hold grows x4.
    assert sel.decide(BAD, t + 100 + CFG.settle_ms) is None and not sel.wide
    assert sel.wide_hold_ms == 4 * CFG.wide_hold_ms
    t2 = t + 100 + CFG.settle_ms
    sel.rate_applied(t2)
    assert calm(sel, GOOD, t2, t2 + 4 * CFG.wide_hold_ms - 1) is None and not sel.wide
    assert sel.decide(GOOD, t2 + 4 * CFG.wide_hold_ms) is None and sel.wide


SHARP = Sample(frames=20, delivered=20, delay_ms=60, recent_ms=300, newest_ms=300, trend_ms=100,
                carry=0.3, tail_frames=100)  # fmt: skip
MILD = Sample(frames=20, delivered=20, delay_ms=60, recent_ms=300, newest_ms=300, trend_ms=100,
              carry=0.8, tail_frames=100)  # fmt: skip


def test_a_sharp_drop_skips_the_floor() -> None:
    sel = TierSelector(1, now_ms=0, wide_step=True)
    assert sel.decide(SHARP, CFG.settle_ms) == 2  # carries 30 %: the floor (~52 %) would not fit
    sel.accepted(2, CFG.settle_ms + 50)
    assert sel.tier == 2 and not sel.wide
    mild = TierSelector(1, now_ms=0, wide_step=True)
    assert mild.decide(MILD, CFG.settle_ms) is None and not mild.wide  # 80 %: try the floor
    jitter = Sample(frames=20, delivered=20, delay_ms=5, recent_ms=40, newest_ms=40, carry=0.3,
                    tail_frames=100)  # fmt: skip
    assert TierSelector(1, 0, wide_step=True).decide(jitter, CFG.settle_ms) is None  # no queue


def test_a_sharp_drop_while_a_narrowing_waits_asks_for_tier2() -> None:
    sel = TierSelector(1, now_ms=0, wide_step=True)
    assert sel.decide(MILD, CFG.settle_ms) is None and not sel.wide  # waits for a pause
    t = CFG.settle_ms
    assert sel.decide(SHARP, t + CFG.settle_ms - 1) is None  # settle first
    assert sel.decide(SHARP, t + CFG.settle_ms) == 2  # well before `rate_wait_ms` is over


def test_a_failed_widening_goes_back_to_the_floor_even_on_a_sharp_drop() -> None:
    sel = TierSelector(1, now_ms=0, wide_step=True)
    assert sel.decide(MILD, CFG.settle_ms) is None and not sel.wide
    t = CFG.settle_ms
    sel.rate_applied(t)
    assert calm(sel, GOOD, t, t + CFG.wide_hold_ms) is None and sel.wide  # widen, not proven yet
    t += CFG.wide_hold_ms
    sel.rate_applied(t)
    assert sel.decide(SHARP, t + CFG.settle_ms) is None and not sel.wide  # the floor fit before


def test_without_the_wide_step_tier1_has_one_rate() -> None:
    sel = TierSelector(1, now_ms=0)
    assert not sel.wide and sel.decide(BAD, 2000) == 2
    sel.accepted(2, 2100)
    assert sel.decide(GOOD, 2100 + CFG.up_hold_ms) == 1
    sel.accepted(1, 2200 + CFG.up_hold_ms)
    assert sel.decide(SILENT, 2200 + 3 * CFG.up_hold_ms) is None and not sel.wide


# --- against the relay's link model ------------------------------------------------------------

AUDIO = {1: (60, 48), 2: (320, 45)}  # tier -> (ms per frame, payload bytes): 6.4 / 1.125 kbps
TEXT_EVERY_MS, TEXT_BYTES = 4000, 40
TICK_MS = 10  # divides DECIDE_MS: the selector runs every 250 ms, as in the gateway
DECIDE_MS = 250


class Call:
    """One caller on a relay link: frames at the tier's rate, acks at the link's outcome time,
    admission on every tier change, the selector asked four times a second."""

    def __init__(
        self,
        kbps: float = 64.0,
        loss_pct: float = 0.0,
        seed: int = 7,
        offset_ms: int = 0,
        audio: dict[int, tuple[int, int]] | None = None,
        jitter_ms: int = 0,
        wide: tuple[int, int] | None = None,
        pause_ms: int = 1500,
        wide2: tuple[int, int] | None = None,
        speech: list[tuple[int, int]] | None = None,
        texts: list[tuple[int, int]] | None = None,
    ) -> None:
        # Talk spurts (start, end ms): tier 1 sends small frames between them, tier 2 nothing (VAD),
        # and a widening waits for the next silence instead of every `pause_ms` (#184).
        self.speech = speech
        # (time, bytes) of each text frame, as the gateway sends one per utterance; else periodic.
        self.texts = sorted(texts) if texts is not None else None
        self.offset_ms = offset_ms  # relay clock minus edge clock, in every t_deliver_ms
        self.audio = audio or AUDIO
        self.jitter_ms = jitter_ms  # extra 0..jitter_ms on each delivery (not a queue)
        self._jitter = random.Random(seed + 1)
        self.queue_at_change_ms: float | None = None  # relay queue wait at the first change
        self.link = Link(LinkConfig(link_kbps=kbps, loss_pct=loss_pct), random.Random(seed))
        assert self.link.try_reserve("c", 1)
        self.meter = LinkMeter()
        kbps2 = None if wide2 is None else wide2[1] * 8 / wide2[0]
        self.sel = TierSelector(1, 0, wide_step=wide is not None, mimi_wide_kbps=kbps2)
        # Tier 1's wide frames; the sender widens at the next pause (every `pause_ms`).
        self.wide, self.pause_ms = wide, pause_ms
        # Tier 2's 16-codebook frames: narrowed at the next frame, widened at a pause (#174).
        self.wide2 = wide2
        self.sent_wide = self.sel.wide
        self._sent_tier = 1
        self.rates: list[tuple[int, bool]] = []  # (time, wide) when a rate step started
        self.ks: list[tuple[int, bool]] = []  # (time, wide) when a tier-2 codebook step started
        self.queue_ms_max: dict[int, float] = {}  # tier -> longest relay queue wait in it
        self.lost_text = 0
        self._audio: set[int] = set()  # audio frames not acked yet (relay keys)
        self.now = self.seq = 0
        self.acks: list[tuple[int, int, bool]] = []
        self.next_audio = self.next_text = 0
        self.changes: list[tuple[int, int]] = []

    @property
    def tier(self) -> int:
        return self.sel.tier

    def _send(self, nbytes: int, text: bool = False) -> None:
        self.seq += 1
        self.meter.sent(self.seq, self.now, nbytes)
        out = self.link.send(self.now, nbytes, key=self.seq)
        self.lost_text += text and not out.delivered
        if not text:
            self._audio.add(self.seq)
        late = self._jitter.randint(0, self.jitter_ms) if self.jitter_ms else 0
        heapq.heappush(self.acks, (max(out.t_ms + late, self.now), self.seq, out.delivered))

    def _drop_stale(self) -> None:
        """As the relay on an accepted step down (contract 4.2, #163): the old tier's audio still
        waiting in the queue is dropped (acked as lost now), and what was behind it leaves earlier.
        """
        dropped, earlier = self.link.drop_waiting(self.now, self._audio)
        gone = set(dropped)
        self.acks = [
            (self.now, seq, False) if seq in gone else (round(t - earlier.get(seq, 0.0)), seq, ok)
            for t, seq, ok in self.acks
        ]
        heapq.heapify(self.acks)

    def _ask(self, tier: int | None) -> None:
        while tier is not None:
            if self.link.try_reserve("c", tier):
                if tier > self.tier:
                    self._drop_stale()
                self.sel.accepted(tier, self.now)
                if not self.changes:
                    wait = self.link.queued_bytes(self.now) * 8 / self.link.config.link_kbps
                    self.queue_at_change_ms = wait
                self.changes.append((self.now, tier))
                return
            tier = self.sel.busy(tier, self.now)

    def run(self, until_ms: int) -> None:
        while self.now < until_ms:
            self.now += TICK_MS
            while self.acks and self.acks[0][0] <= self.now:
                t_ms, seq, delivered = heapq.heappop(self.acks)
                self._audio.discard(seq)
                self.meter.acked(seq, delivered, t_ms + self.offset_ms, self.now)
            if self.tier in self.audio and self.now >= self.next_audio:
                every, nbytes = self.audio[self.tier]
                if self.tier == 1 and self.sent_wide and self.wide is not None:
                    every, nbytes = self.wide
                if self.tier == 2 and self.sent_wide and self.wide2 is not None:
                    every, nbytes = self.wide2
                if not self.speaking:
                    nbytes = SILENT_BYTES[self.sent_wide] if self.tier == 1 else 0
                if nbytes:
                    self._send(nbytes)
                self.next_audio = self.now + every
            if self.texts is not None:
                while self.texts and self.texts[0][0] <= self.now:
                    self._send(self.texts.pop(0)[1], text=True)
            elif self.now >= self.next_text:
                self._send(TEXT_BYTES, text=True)
                self.next_text = self.now + TEXT_EVERY_MS
            if self.now % DECIDE_MS == 0:
                sample = self.meter.sample(self.now, self.sel.changed_ms, self.sel.window_ms)
                self._ask(self.sel.decide(sample, self.now))
                self._retune()
                wait = self.link.queued_bytes(self.now) * 8 / self.link.config.link_kbps
                self.queue_ms_max[self.tier] = max(self.queue_ms_max.get(self.tier, 0.0), wait)

    def _retune(self) -> None:
        """As `SenderLeg._retune`: a narrowing starts at once, a widening in a pause (#170).

        A new tier starts at the selector's step: tier 1 at the floor, tier 2 wide on the way down
        if tier 1 showed the link carrying it (#174).
        """
        if self.tier != self._sent_tier:
            self._sent_tier, self.sent_wide = self.tier, self.sel.wide
        if not self.sel.has_step(self.tier):
            return
        want = self.sel.wide
        if want != self.sent_wide:
            pause = not self.speaking if self.speech is not None else self.now % self.pause_ms == 0
            if want and not pause:
                return
            self.sent_wide = want
            (self.rates if self.tier == 1 else self.ks).append((self.now, want))
        self.sel.rate_applied(self.now)

    @property
    def speaking(self) -> bool:
        return self.speech is None or any(a <= self.now < b for a, b in self.speech)

    def set_kbps(self, kbps: float) -> None:
        self.link.update(self.now, link_kbps=kbps)


# Tier 1's frames in silence, at the floor and wide (dry run 04:00, relay payload: ~2.8 / 3.2 kbps).
SILENT_BYTES = {False: 21, True: 24}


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


@pytest.mark.parametrize("payload", [48, 64])  # tier-1 frame, plain and sealed (+16 B tag)
def test_narrowing_is_caught_within_a_second_so_tier2_waits_less(payload: int) -> None:
    # #145: before, the median had to reach 600 ms (2.5 s at 3 kbps) while tier 1 filled the
    # relay's 1.5 s queue, and tier 2's first frames waited behind all of it.
    call = Call(audio={1: (60, payload), 2: (320, payload - 3)})
    call.run(5000)
    call.set_kbps(3.0)
    call.run(15_000)
    assert [t for _, t in call.changes] == [2]
    assert call.changes[0][0] - 5000 <= 1000
    assert call.queue_at_change_ms is not None and call.queue_at_change_ms < 1500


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


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_delivery_jitter_is_not_a_queue(seed: int) -> None:
    # Up to 200 ms of random extra delay per frame on a wide link: no step down.
    call = Call(seed=seed, jitter_ms=200)
    call.run(120_000)
    assert call.changes == []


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


@pytest.mark.parametrize("loss_pct", [8.0, 10.0, 15.0])
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_random_loss_inside_the_band_does_not_flap(loss_pct: float, seed: int) -> None:
    # Moderate loss on a link with room for tier 1. Stepping down does not reduce random loss,
    # so the call should settle instead of cycling.
    call = Call(kbps=64.0, loss_pct=loss_pct, seed=seed)
    call.run(180_000)
    assert len(call.changes) <= 4


def narrow_and_restore(call: Call) -> list[int]:
    call.run(5000)
    call.set_kbps(3.0)
    call.run(30_000)
    call.set_kbps(0.8)
    call.run(50_000)
    call.set_kbps(64.0)
    call.run(120_000)
    return [tier for _, tier in call.changes]


@pytest.mark.parametrize("seed", [0, 1, 2, 3])
def test_lossy_link_still_steps_with_the_width_and_climbs_back(seed: int) -> None:
    call = Call(loss_pct=10.0, seed=seed)
    assert narrow_and_restore(call) == [2, 3, 2, 1]


@pytest.mark.parametrize("offset_ms", [-5000, 5000])
def test_clock_offset_between_edge_and_relay_changes_nothing(offset_ms: int) -> None:
    same_clock, skewed = Call(), Call(offset_ms=offset_ms)
    assert narrow_and_restore(skewed) == narrow_and_restore(same_clock) == [2, 3, 2, 1]
    assert skewed.changes == same_clock.changes


@pytest.mark.parametrize("seed", [0, 1, 2, 3])
def test_heavy_loss_steps_down_in_order_and_climbs_back_when_it_clears(seed: int) -> None:
    # Width stays at 64 kbps; only loss changes. Bad loss walks 1 -> 2 -> 3 without skipping
    # (tier 3 may probe up and back), a clean link brings the call back to tier 1.
    call = Call(seed=seed)
    call.run(5000)
    call.link.update(call.now, loss_pct=50.0)
    call.run(45_000)
    assert [tier for _, tier in call.changes][:2] == [2, 3]
    assert call.changes[0][0] - 5000 <= 6000  # tier 1 sends many frames: it leaves quickly
    call.link.update(call.now, loss_pct=0.0)
    cleared = call.now
    call.run(cleared + 60_000)
    after = [tier for t, tier in call.changes if t > cleared]
    assert call.tier == 1 and after[-1] == 1 and after[-2:] in ([2, 1], [1])


# --- tier 1's wide step against the relay's link model -------------------------------------------

WIDE = (60, 123)  # 3 NB Opus packets at 16 kbps: 16.4 kbps (the default wide rate, #170)
WIDE12 = (60, 93)  # at 12 kbps: 12.4 kbps


def test_a_link_too_narrow_for_12_kbps_settles_on_the_floor_in_tier_1() -> None:
    call = Call(wide=WIDE)
    call.run(5000)
    assert call.rates == [] and call.sent_wide
    call.set_kbps(10.0)  # 12.4 kbps no longer fits, 6.4 does
    call.run(9000)
    assert call.rates and call.rates[0][1] is False and call.rates[0][0] <= 8000
    call.run(60_000)
    assert call.changes == [] and call.tier == 1  # never down to tier 2
    # Widening probes fail on this link; each one doubles the hold, so they stay rare.
    assert sum(1 for _, wide in call.rates if wide) <= 3
    call.set_kbps(64.0)
    call.run(60_000 + 2 * CFG.up_hold_max_ms)
    assert call.sent_wide and call.changes == []


@pytest.mark.parametrize("wide", [WIDE, WIDE12])
@pytest.mark.parametrize("kbps", [1.5, 2.0, 3.0, 4.0, 5.0, 6.0])
def test_a_sharp_drop_reaches_tier2_no_later_than_one_rate(
    wide: tuple[int, int], kbps: float
) -> None:
    # 64 -> 3 kbps: neither rate fits, so the floor is skipped (#160 review: no slower than main,
    # #170: the 16 kbps frames' bigger queue goes, the relay drops it at the step down, 4.2).
    one_rate = Call()
    one_rate.run(5000)
    one_rate.set_kbps(kbps)
    one_rate.run(20_000)
    call = Call(wide=wide)
    call.run(5000)
    call.set_kbps(kbps)
    call.run(20_000)
    # At 1.5 kbps tier 2 does not hold either (one rate also goes on to 3): pin the first step.
    assert [t for _, t in call.changes][: 1 if kbps < 2.0 else None] == [2]
    # The first tier-2 frame waits behind what is left in the queue at the change: the relay drops
    # waiting audio but not a frame already on the wire, and a wide one takes longer (#170).
    arrive = call.changes[0][0] + (call.queue_at_change_ms or 0)
    main = one_rate.changes[0][0] + (one_rate.queue_at_change_ms or 0)
    on_wire_ms = wide[1] * 8 / kbps
    # Under 2 kbps the first wide frame after the drop is acked only after it left the wire, one
    # decision tick later than the floor's (16 kbps at 1.5 kbps: 6544 vs 5819 ms).
    late_ms = on_wire_ms + (DECIDE_MS if kbps < 2.0 else 0)
    assert arrive <= main + (0 if kbps == 3.0 else late_ms)  # 3 kbps: the stage step


def test_a_sharp_drop_skips_the_floor_and_climbs_back_wide() -> None:
    call = Call(wide=WIDE)
    call.run(5000)
    call.set_kbps(3.0)
    call.run(20_000)
    assert call.rates == [] and [t for _, t in call.changes] == [2]
    call.set_kbps(64.0)
    back = call.now
    call.run(back + 2 * CFG.up_hold_ms + CFG.wide_hold_ms + 2000)
    assert call.tier == 1 and call.sent_wide  # tier 2 -> floor -> wide, each after its hold
    ((t_up, _),) = [(t, tier) for t, tier in call.changes if t > back]
    ((t_wide, _),) = [(t, w) for t, w in call.rates if t > back]
    assert t_wide - t_up >= CFG.wide_hold_ms


def test_10_then_3_kbps_steps_wide_floor_tier2() -> None:
    call = Call(wide=WIDE)
    call.run(5000)
    call.set_kbps(10.0)  # a mild narrowing: 12.4 kbps no longer fits, 6.4 does
    call.run(15_000)
    assert call.changes == [] and not call.sent_wide
    call.set_kbps(3.0)  # from the floor, as without the wide step
    call.run(25_000)
    assert [t for _, t in call.changes] == [2] and call.changes[0][0] - 15_000 <= 2000


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_delivery_jitter_is_not_a_sharp_drop(seed: int) -> None:
    call = Call(seed=seed, jitter_ms=200, wide=WIDE)
    call.run(120_000)
    assert call.changes == [] and call.rates == []


@pytest.mark.parametrize("wide", [WIDE, WIDE12])
@pytest.mark.parametrize("pause_ms", [1000, 1500, 2500, 4000])
@pytest.mark.parametrize("kbps", [round(6.8 + i / 10, 1) for i in range(13)])
def test_a_link_between_the_rates_does_not_oscillate(
    wide: tuple[int, int], pause_ms: int, kbps: float
) -> None:
    # #160 review: 6.8-7.6 kbps cycled 12 -> 6 -> 2 -> 1 -> 12 every ~31 s (19-21 tier changes and
    # lost text in 300 s). The floor drains the wide rate's queue in place, and widening has its
    # own hold that grows x4 per failed try. #170 at 16 kbps: a widening that queues fills the
    # relay twice as fast, so it narrows at once (next frame, no settle), not at the next pause.
    call = Call(wide=wide, pause_ms=pause_ms)
    call.run(5000)
    call.set_kbps(kbps)
    call.run(305_000)
    assert len(call.changes) <= 2 and call.lost_text == 0
    assert sum(1 for _, wide in call.rates if wide) <= 3


STAGE_KBPS = (64.0, 10.0, 4.0, 0.6, 4.0, 64.0)  # the stage schedule, 20 s a step (dry run 04:00)


def turns(seed: int, mine: int) -> list[tuple[int, int]]:
    """Two callers taking 4-6.5 s turns 1-3 s apart, as in the dry run; `mine`: this one's."""
    rng = random.Random(seed)
    t, i, out = rng.randint(0, 3000), 0, []
    while t < 130_000:
        length = rng.randint(4000, 6500)
        if i % 2 == mine:
            out.append((t, t + length))
        t += length + rng.randint(1000, 3000)
        i += 1
    return out


@pytest.mark.parametrize("mine", [0, 1])
@pytest.mark.parametrize("seed", range(10))
def test_the_stage_schedule_reaches_tier2_at_the_first_speech_on_4_kbps(
    seed: int, mine: int
) -> None:
    # #184: after the 10 kbps step the floor widened in a pause on the 4 kbps link (its silent
    # frames fit without a queue) and reached tier 2 12 s after the step, behind the narrowing's
    # settle. Silence on the 4 kbps link tells nothing, so the first speech after the step counts.
    speech = turns(seed, mine)
    call = Call(wide=WIDE, seed=seed, speech=speech)
    for i, kbps in enumerate(STAGE_KBPS):
        call.set_kbps(kbps)
        call.run((i + 1) * 20_000)
        if i == 2:  # 0.6 kbps can lose a text frame at its k2 -> k3 step, as on main
            assert call.lost_text == 0
    first = next(max(a, 40_000) for a, b in speech if b > 40_000)
    tier2 = next(t for t, tier in call.changes if tier == 2 and t >= 40_000)
    assert tier2 - first <= 1500
    assert not [t for t, wide in call.rates if wide and 40_000 <= t < 60_000]


def test_failed_widenings_back_off_x4_and_a_proven_one_resets() -> None:
    sel = TierSelector(1, now_ms=0, wide_step=True)
    assert sel.decide(MILD, CFG.settle_ms) is None and not sel.wide
    t = CFG.settle_ms
    sel.rate_applied(t)
    assert sel.wide_hold_ms == CFG.wide_hold_ms  # the call's start at 12 kbps was no widening
    assert calm(sel, GOOD, t, t + CFG.wide_hold_ms - 1) is None and not sel.wide
    assert sel.decide(GOOD, t + CFG.wide_hold_ms) is None and sel.wide
    t += CFG.wide_hold_ms
    sel.rate_applied(t)
    assert sel.decide(MILD, t + CFG.settle_ms) is None and not sel.wide  # a queue under the try
    assert sel.wide_hold_ms == 4 * CFG.wide_hold_ms
    t += CFG.settle_ms
    sel.rate_applied(t)
    assert calm(sel, GOOD, t, t + 4 * CFG.wide_hold_ms) is None and sel.wide
    t += 4 * CFG.wide_hold_ms
    sel.rate_applied(t)
    calm(sel, GOOD, t, t + CFG.probe_ms)  # this one held
    assert sel.wide_hold_ms == CFG.wide_hold_ms


QUIET = dataclasses.replace(GOOD, goodput_kbps=2.8)  # tier 1 in silence: small frames, no queue


def test_tier1_widens_and_proves_a_widening_only_while_it_carries_speech() -> None:
    # #184: a 4 kbps link carries tier 1's silent frames without a queue, so calm in silence
    # proves nothing about the wide rate.
    sel = TierSelector(1, now_ms=0, wide_step=True)
    assert sel.decide(MILD, CFG.settle_ms) is None and not sel.wide
    t = CFG.settle_ms
    sel.rate_applied(t)
    assert calm(sel, QUIET, t, t + 3 * CFG.wide_hold_ms) is None and not sel.wide
    t += 3 * CFG.wide_hold_ms
    assert calm(sel, GOOD, t, t + CFG.wide_busy_ms - 250) is None and not sel.wide
    assert sel.decide(QUIET, t + CFG.wide_busy_ms) is None and not sel.wide  # only while busy now
    assert sel.decide(GOOD, t + CFG.wide_busy_ms + 250) is None and sel.wide
    t += CFG.wide_busy_ms + 250
    sel.rate_applied(t)
    # Silence under the widening does not prove it either: the next queue counts it as failed.
    calm(sel, QUIET, t, t + 2 * CFG.probe_ms)
    t += 2 * CFG.probe_ms
    assert sel.decide(MILD, t + 250) is None and not sel.wide
    assert sel.wide_hold_ms == 4 * CFG.wide_hold_ms


def test_the_floor_drains_a_narrowing_queue_in_place() -> None:
    sel = TierSelector(1, now_ms=0, wide_step=True)
    assert sel.decide(MILD, CFG.settle_ms) is None and not sel.wide
    sel.rate_applied(CFG.settle_ms)
    t = 2 * CFG.settle_ms
    queued = Sample(frames=20, delivered=20, delay_ms=900, recent_ms=900, trend_ms=0, carry=1.05,
                    tail_frames=100)  # fmt: skip
    assert verdict(queued, CFG) == "bad"
    assert sel.decide(queued, t) is None and sel.tier == 1  # draining: stay on the floor
    worse = dataclasses.replace(queued, carry=0.7)
    assert sel.decide(worse, t + 250) == 2  # not draining: the link narrowed again


# --- tier 2's codebook step (gateway, contract 8.4, #174) ---------------------------------------

K16 = 89 * 8 / 320  # 16 codebooks on the wire: 2.225 kbps (8: 1.125)
QUEUED = Sample(frames=20, delivered=20, delay_ms=60, recent_ms=500, low_ms=0, trend_ms=100,
                carry=0.6, tail_frames=100)  # fmt: skip


def at_rate(kbps: float | None, **kw: Any) -> Sample:
    """Behind a queue: deliveries spaced by the link, so both rates are the link's."""
    return dataclasses.replace(QUEUED, rate_kbps=kbps, link_kbps=kbps, **kw)


def test_down_into_tier2_lands_wide_only_on_a_link_shown_to_carry_it() -> None:
    for rate, wide in [(3.0, True), (2.0, False), (None, False)]:
        sel = TierSelector(1, now_ms=0, mimi_wide_kbps=K16)
        assert not sel.wide  # tier 1 has one rate here
        assert sel.decide(at_rate(rate) if rate else BAD, CFG.settle_ms) == 2
        sel.accepted(2, CFG.settle_ms + 50)
        assert sel.tier == 2 and sel.wide is wide, rate
    redial = TierSelector(2, now_ms=0, mimi_wide_kbps=K16)
    assert not redial.wide  # a dial redone in tier 2 starts on the floor
    # Right after a sharp drop the newest deliveries still mix in ones sent before it: `rate_kbps`
    # is over the link, and only `link_kbps` (deliveries that queued) tells the link (#174).
    mixed = TierSelector(1, now_ms=0, mimi_wide_kbps=K16)
    assert mixed.decide(dataclasses.replace(at_rate(3.1), link_kbps=None), CFG.settle_ms) == 2
    mixed.accepted(2, CFG.settle_ms + 50)
    assert not mixed.wide


def test_tier2_wide_narrows_first_and_a_sharp_drop_skips_the_floor() -> None:
    def wide2() -> TierSelector:
        sel = TierSelector(1, now_ms=0, mimi_wide_kbps=K16)
        sel.decide(at_rate(4.0), CFG.settle_ms)
        sel.accepted(2, CFG.settle_ms)
        assert sel.wide
        return sel

    t = 2 * CFG.settle_ms
    sel = wide2()
    assert sel.decide(at_rate(1.8), t) is None and not sel.wide  # 16 -> 8, no relay message
    sel.rate_applied(t)  # the sender narrows at the next payload
    assert sel.decide(at_rate(1.0, trend_ms=50, delay_ms=700), t + CFG.settle_ms) == 3
    assert wide2().decide(at_rate(0.8), t) == 3  # under the floor's share of 16: straight to 3
    assert wide2().decide(at_rate(0.8, recent_ms=40), t) is None  # no queue: not a drop


def test_tier2_wide_asks_for_tier3_once_held_acks_show_the_floor_cannot_fit() -> None:
    sel = TierSelector(1, now_ms=0, mimi_wide_kbps=K16)
    sel.decide(at_rate(4.0), CFG.settle_ms)
    sel.accepted(2, CFG.settle_ms)
    t = 2 * CFG.settle_ms + 500  # settled, before the up-step's hold
    quiet = dataclasses.replace(GOOD, recent_ms=200, low_ms=200)  # no delivery shows a queue yet
    assert sel.decide(dataclasses.replace(quiet, held_kbps=2.0), t) is None and sel.wide
    assert sel.decide(dataclasses.replace(quiet, held_kbps=1.0), t + 250) == 3


def test_the_tier2_floor_drains_a_narrowing_for_a_while_and_only_without_loss() -> None:
    def narrowed() -> tuple[TierSelector, int]:
        sel = TierSelector(1, now_ms=0, mimi_wide_kbps=K16)
        sel.decide(at_rate(4.0), CFG.settle_ms)
        sel.accepted(2, CFG.settle_ms)
        t = 2 * CFG.settle_ms
        assert sel.decide(at_rate(1.8), t) is None and not sel.wide  # 16 -> 8
        sel.rate_applied(t)
        return sel, t

    # The floor barely carries what it sends (1.6 kbps sealed): `carry` near 1, the delay stays.
    level = dataclasses.replace(QUEUED, delay_ms=700, trend_ms=0, carry=0.99)
    assert verdict(level, CFG) == "bad"
    sel, t = narrowed()
    assert sel.decide(level, t + CFG.settle_ms) is None  # draining, for now
    assert sel.decide(level, t + CFG.drain_max_ms) == 3
    sel, t = narrowed()
    lost = dataclasses.replace(level, tail_lost=1)
    assert sel.decide(lost, t + CFG.settle_ms) == 3


def test_tier2_floor_widens_after_its_hold_even_while_tier1_is_refused() -> None:
    sel = TierSelector(3, now_ms=0, mimi_wide_kbps=K16)
    assert sel.decide(SILENT, CFG.up_hold_ms) == 2
    sel.accepted(2, CFG.up_hold_ms)
    assert not sel.wide  # up from tier 3: the floor first
    t = CFG.up_hold_ms
    for k in range(1, 4):  # tier 1 does not fit the admission: refused after every hold
        assert sel.decide(GOOD, t + k * CFG.up_hold_ms) == 1
        assert sel.busy(1, t + k * CFG.up_hold_ms) is None
    assert sel.decide(GOOD, t + CFG.wide_hold_ms) is None and sel.wide  # the link was good
    sel.rate_applied(t + CFG.wide_hold_ms)
    fits = at_rate(2.4, carry=None, recent_ms=240, low_ms=100)  # a text frame set `low`
    assert sel.decide(fits, t + CFG.wide_hold_ms + 500) is None and sel.wide
    # A link under the wide rate: the queue grows past what delivery jitter adds (#187).
    jitter = at_rate(2.0, carry=None, recent_ms=240, low_ms=100)
    assert sel.decide(jitter, t + CFG.wide_hold_ms + 750) is None and sel.wide
    short = at_rate(2.0, carry=None, recent_ms=600, low_ms=100)
    assert sel.decide(short, t + CFG.wide_hold_ms + 1000) is None and not sel.wide  # at once
    assert sel.wide_hold_ms == 4 * CFG.wide_hold_ms


@pytest.mark.parametrize(
    "queued",
    [{"held_kbps": 1.5}, {"tail_lost": CFG.tail_lost_bad}, {"delay_ms": CFG.delay_bad_ms}],
)
def test_tier2_wide_still_narrows_on_a_queue_jitter_cannot_fake(queued: dict[str, Any]) -> None:
    """#187 review: a jitter-sized spread no longer narrows 16 codebooks, but held acks under the
    wide rate, a lossy tail or a long median delay still do, without the 450 ms spread."""
    sel = TierSelector(3, now_ms=0, mimi_wide_kbps=K16)
    assert sel.decide(SILENT, CFG.up_hold_ms) == 2
    sel.accepted(2, CFG.up_hold_ms)
    t = CFG.up_hold_ms
    for k in range(1, 4):  # tier 1 refused, as in the test above
        assert sel.decide(GOOD, t + k * CFG.up_hold_ms) == 1
        assert sel.busy(1, t + k * CFG.up_hold_ms) is None
    t += CFG.wide_hold_ms
    assert sel.decide(GOOD, t) is None and sel.wide
    sel.rate_applied(t)
    jitter = at_rate(2.0, carry=None, recent_ms=240, low_ms=100)
    assert sel.decide(jitter, t + 250) is None and sel.wide
    assert sel.decide(dataclasses.replace(jitter, **queued), t + 500) in (None, 3)
    assert not sel.wide or sel.tier == 3


def test_the_tier2_floor_drains_a_failed_widening_before_carry_has_its_deliveries() -> None:
    sel = TierSelector(2, now_ms=0, mimi_wide_kbps=K16)
    t = CFG.wide_hold_ms
    assert sel.decide(GOOD, t) == 1 and sel.busy(1, t) is None  # tier 1 first, refused
    assert sel.decide(GOOD, t + 250) is None and sel.wide
    t += 250
    sel.rate_applied(t)
    assert sel.decide(at_rate(2.0, carry=None), t + 500) is None and not sel.wide
    sel.rate_applied(t + 500)
    queued = Sample(frames=4, delivered=4, delay_ms=900, recent_ms=860, low_ms=790, trend_ms=-40,
                    rate_kbps=2.0, tail_frames=100)  # fmt: skip
    assert verdict(queued, CFG) == "bad"
    assert sel.decide(queued, t + 500 + CFG.settle_ms) is None and sel.tier == 2  # draining
    growing = dataclasses.replace(queued, trend_ms=40)
    assert sel.decide(growing, t + 750 + CFG.settle_ms) == 3


SEALED = {1: (60, 64), 2: (320, 61)}  # tier-1 and tier-2 floor frames with the 16-byte tag
WIDE2 = (320, 89)
WIDE2_SEALED = (320, 105)


def wide2_call(sealed: bool, **kw: object) -> Call:
    audio, wide2 = (SEALED, WIDE2_SEALED) if sealed else (AUDIO, WIDE2)
    return Call(audio=audio, wide2=wide2, **kw)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("sealed", [False, True])
@pytest.mark.parametrize("kbps", [2.0, 2.5, 3.0, 4.0])
def test_tier2_codebooks_do_not_oscillate_on_2_to_4_kbps(kbps: float, sealed: bool) -> None:
    call = wide2_call(sealed)
    call.run(5000)
    call.set_kbps(kbps)
    call.run(305_000)
    assert [t for _, t in call.changes] == [2] and call.lost_text == 0
    assert sum(1 for _, wide in call.ks if wide) <= 3  # failed widenings back off x4
    wire = (WIDE2_SEALED if sealed else WIDE2)[1] * 8 / 320 + TEXT_BYTES * 8 / TEXT_EVERY_MS
    if kbps >= CFG.wide_margin * wire:  # room for 16 codebooks: they are what the call ends on
        assert call.sent_wide


@pytest.mark.parametrize("sealed", [False, True])
def test_tier2_wide_at_4_kbps_is_no_slower_and_queues_one_frame_at_most(sealed: bool) -> None:
    main = Call(audio=SEALED if sealed else AUDIO)
    call = wide2_call(sealed)
    for c in (main, call):
        c.run(5000)
        c.set_kbps(4.0)
        c.run(60_000)
    assert call.changes == main.changes and call.sent_wide and call.ks == []
    frame_ms = (WIDE2_SEALED if sealed else WIDE2)[1] * 8 / 4.0  # one wide frame on the wire
    assert call.queue_ms_max[2] <= main.queue_ms_max[2] + frame_ms


def test_a_sharp_drop_from_tier2_wide_reaches_tier3_without_losing_text() -> None:
    main, call = Call(), wide2_call(False)
    for c in (main, call):
        c.run(5000)
        c.set_kbps(3.0)
        c.run(30_000)
        c.set_kbps(0.8)
        c.run(50_000)
    assert call.sent_wide is False and call.ks == []  # never through the floor
    assert [t for _, t in call.changes] == [t for _, t in main.changes] == [2, 3]
    assert call.changes[1][0] - main.changes[1][0] <= 1000 and call.lost_text == 0
    call.set_kbps(64.0)
    call.run(120_000)
    assert [t for _, t in call.changes] == [2, 3, 2, 1]


def test_tier3_climbs_to_the_tier2_floor_then_widens() -> None:
    call = wide2_call(False)
    call.run(5000)
    call.set_kbps(0.8)
    call.run(30_000)
    assert call.tier == 3
    call.set_kbps(3.0)
    call.run(120_000)
    ((t_up, _),) = [(t, tier) for t, tier in call.changes if t > 30_000]
    assert call.tier == 2 and call.sent_wide and call.lost_text == 0
    ((t_wide, _),) = call.ks
    assert t_wide - t_up >= CFG.wide_hold_ms


WIDE_SEALED = (60, 139)  # tier 1's wide frames with the 16-byte tag


@pytest.mark.parametrize("sealed", [False, True])
@pytest.mark.parametrize("kbps", [1.6, 2.0, 3.0, 4.0])
def test_a_sharp_drop_from_tier1_wide_enters_tier2_at_what_the_link_carries(
    kbps: float, sealed: bool
) -> None:
    """Opus wide on (the default, #175): right after the drop the newest deliveries mix in frames
    sent before it, so tier 2 enters wide only on the link's rate measured behind the queue."""
    wide = WIDE_SEALED if sealed else WIDE
    main = Call(audio=SEALED if sealed else AUDIO, wide=wide)
    call = wide2_call(sealed, wide=wide)
    for c in (main, call):
        c.run(5000)
        c.set_kbps(kbps)
    while call.tier == 1:
        call.run(call.now + DECIDE_MS)
    k16 = (WIDE2_SEALED if sealed else WIDE2)[1] * 8 / 320
    if kbps < CFG.wide_margin * k16:
        assert not call.sent_wide  # 16 codebooks would not fit: the floor
    if kbps >= 4.0:
        assert call.sent_wide  # the demo's tier-2 step (#174): 16 codebooks at once
    # Before the floor's first widening: no longer a queue than main's, but for one wide frame.
    for c in (main, call):
        c.run(5000 + CFG.wide_hold_ms)
    frame_ms = k16 * 320 / kbps if call.sent_wide else 0.0
    assert call.queue_ms_max[2] <= main.queue_ms_max[2] + frame_ms
    for c in (main, call):
        c.run(305_000)
    assert call.lost_text == main.lost_text == 0
    assert len(call.changes) <= len(main.changes)


@pytest.mark.parametrize("sealed", [False, True])
@pytest.mark.parametrize("kbps", [0.6, 0.8])
def test_a_drop_from_tier2_wide_reaches_tier3_as_fast_as_the_floor_does(
    kbps: float, sealed: bool
) -> None:
    """4 kbps (16 codebooks) to under the floor, at 16 moments across a text frame's period: the
    queue holds every ack back, so tier 3 follows the held acks, no later than from the floor."""
    wide = WIDE_SEALED if sealed else WIDE
    t3: dict[bool, list[int]] = {False: [], True: []}
    lost = dict.fromkeys(t3, 0)
    for k16 in t3:
        for phase in range(16):
            c = wide2_call(sealed, wide=wide) if k16 else Call(audio=SEALED if sealed else AUDIO)
            c.run(5000)
            c.set_kbps(4.0)
            c.run(65_000 + phase * 250)
            assert c.tier == 2 and c.sent_wide is k16
            t0, n = c.now, len(c.changes)
            c.set_kbps(kbps)
            c.run(t0 + 10_000)
            assert [tier for _, tier in c.changes[n:]] == [3]
            t3[k16].append(c.changes[n][0] - t0)
            lost[k16] += c.lost_text
    assert sum(t3[True]) <= sum(t3[False]) and max(t3[True]) <= max(t3[False])
    assert lost[True] <= lost[False] + 1


# Recorded from main before #174 on this harness: without tier 2's codebook step (the default,
# `mimi_wide_kbps` None) every decision, rate step and lost text frame stays the same.
MAIN_TRACES = [
    (
        True, 0, 0.0, 7, ((3.0, 25_000), (1.0, 45_000), (64.0, 105_000)),
        [(5500, 2), (26000, 3), (50000, 2), (56000, 1)], [(76500, True)], 0,
    ),
    (
        True, 200, 0.0, 2, ((1.2, 25_000), (64.0, 85_000)),
        [(6500, 3), (30500, 2), (36500, 1)], [(57000, True), (60250, False)], 0,
    ),
    (
        True, 0, 3.0, 1, ((10.0, 25_000), (1.6, 45_000), (64.0, 105_000)),
        [(25750, 2), (45500, 1)], [(6000, False), (66000, True)], 0,
    ),
    (  # a refused up-step restarts the calm and delays proving the last one
        False, 100, 0.0, 3, ((1.6, 45_000), (64.0, 105_000)),
        [(5750, 2), (9000, 3), (15000, 2), (32750, 3), (44750, 2), (54750, 1)], [], 0,
    ),
    (
        True, 0, 0.0, 0, ((0.8, 25_000), (64.0, 85_000)),
        [(9000, 3), (27000, 2), (33000, 1)], [(7000, False), (54000, True)], 1,
    ),
]  # fmt: skip


@pytest.mark.parametrize(
    ("wide", "jitter_ms", "loss_pct", "seed", "steps", "changes", "rates", "lost_text"),
    MAIN_TRACES,
)
def test_without_the_tier2_step_decisions_match_main(
    wide: bool,
    jitter_ms: int,
    loss_pct: float,
    seed: int,
    steps: tuple[tuple[float, int], ...],
    changes: list[tuple[int, int]],
    rates: list[tuple[int, bool]],
    lost_text: int,
) -> None:
    call = Call(wide=WIDE if wide else None, jitter_ms=jitter_ms, loss_pct=loss_pct, seed=seed)
    call.run(5000)
    for kbps, until_ms in steps:
        call.set_kbps(kbps)
        call.run(until_ms)
    assert (call.changes, call.rates, call.lost_text) == (changes, rates, lost_text)


def utterance_texts(speech: list[tuple[int, int]], seed: int) -> list[tuple[int, int]]:
    """One sealed text frame per utterance, 0.3-1.2 s after it ends (Whisper), 31-86 bytes."""
    rng = random.Random(seed + 99)
    return [(b + rng.randint(300, 1200), rng.randint(15, 70) + 16) for _, b in speech]


@pytest.mark.parametrize("jitter_ms", [0, 100, 200])
@pytest.mark.parametrize("mine", [0, 1])
@pytest.mark.parametrize("seed", range(10))
def test_the_stage_schedule_keeps_16_codebooks_on_the_4_kbps_step(
    seed: int, mine: int, jitter_ms: int
) -> None:
    """#187: on the stage schedule with 16 codebooks on, tier 2 enters wide on the way down and
    keeps 16 for the 4 kbps step. Before: as an utterance ended, a text frame after the last
    payloads set `low_ms` and the silence made `rate_kbps` small, so `_sharp` sent the call to
    tier 3 on a link that carries 16 codebooks; and 100-200 ms of delivery jitter faked a queue
    that narrowed 16 to 8 (the b-a leg of round 2b, a gateway on a home uplink)."""
    speech = turns(seed, mine)
    call = Call(
        audio=SEALED, wide=WIDE_SEALED, wide2=WIDE2_SEALED, seed=seed, speech=speech,
        texts=utterance_texts(speech, seed), jitter_ms=jitter_ms,
    )  # fmt: skip
    in_step: list[tuple[int, bool]] = []
    for i, kbps in enumerate(STAGE_KBPS):
        call.set_kbps(kbps)
        while call.now < (i + 1) * 20_000:
            call.run(call.now + DECIDE_MS)
            if i == 2 and call.tier == 2:
                in_step.append((call.now, call.sent_wide))
    assert call.lost_text == 0
    if jitter_ms == 200 and not in_step[0][1]:
        return  # jitter faked a narrower link at the entry: the floor (#183), as on main
    assert [tier for t, tier in call.changes if 40_000 <= t < 60_000] == [2]
    assert in_step and all(wide for _, wide in in_step)
