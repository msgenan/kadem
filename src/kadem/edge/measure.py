"""Link measurement from relay acks (contract 4.3): goodput, loss and one-way delay.

Acks are the only input. The delay of a frame is `t_deliver_ms - t_send_ms` (queue wait included,
no return path), a frame acked with `delivered:false` is lost, and a frame with no ack after
`timeout_ms` counts as lost too. Pure logic: every call takes the current time `now_ms`.

`t_send_ms` is the edge's clock and `t_deliver_ms` the relay's, so the raw delay also carries the
offset between the two clocks. The meter reports delay relative to the lowest raw delay seen in
the call: a constant offset (and the link's fixed latency) cancels, what is left is queue wait and
jitter, which is what tells a narrowing link.

Delay, goodput and the time-window loss cover the frames settled (acked or timed out) in the last
`window_ms`, so a step in the link shows up as soon as the first acks after it arrive. Loss also
comes as a count over the newest `tail` frames (`tail_lost` of `tail_frames`): random loss needs
many frames to tell 15 % from 30 %, more than a short window holds at tier 2. `since_ms` narrows
everything to frames sent after a moment, e.g. a tier change, so the old tier's frames do not judge
the new one.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from statistics import fmean, median

HISTORY_MS = 45_000  # settled frames kept: TAIL tier-2 frames take 33 s
TAIL = 100  # frames in the loss count
RECENT = 3  # newest deliveries in `recent_ms`: one late frame alone is jitter, not a queue
CARRY = 8  # newest deliveries in `carry`: fewer let 200 ms of jitter look like a queue
# Newest deliveries in `rate_kbps`: few, so a narrowing caught within a second (#145) is measured on
# deliveries at the new rate, not on ones still spaced by the send rate from before it.
RATE = 4
TIMEOUT_MS = 2500  # the relay acks within queue_ms_max (1500) + latency; later means lost


@dataclass(frozen=True)
class Settled:
    seq: int
    t_send_ms: int
    t_settle_ms: int  # edge time the ack arrived (or the timeout fired)
    nbytes: int
    delivered: bool
    delay_ms: int | None  # raw `t_deliver_ms - t_send_ms` (two clocks); None when lost


@dataclass(frozen=True)
class Sample:
    """Link statistics. `delay_ms` and `trend_ms` are None without deliveries in the window.

    `delay_ms` is the median delay over the lowest one seen in the call. `recent_ms` is the same for
    the newest `RECENT` deliveries only (by send time), so a queue that started building a moment
    ago shows up before it moves the median; `newest_ms` is the newest delivery's alone (one late
    frame can be jitter, so only use it next to `carry`). `low_ms` is the lowest delay in the
    sample on the same scale: a frame's own time on the wire (a 89-byte tier-2 frame takes 240 ms
    at 3 kbps) is in it, so `recent_ms - low_ms` is what a queue added. `trend_ms` is the mean delay
    of the newer half of the deliveries (by send time) minus that of the older half: positive while
    a queue builds up, negative while it drains. `carry` is the send span over the delivery span
    (relay clock) of the newest `CARRY` deliveries: about 1 while the link keeps up, the link's
    share of the send rate while a queue builds (0.25: it carries a quarter of what is sent).
    `rate_kbps` is the payload rate of the newest `RATE` deliveries (at least two) over their
    delivery span: what the link carries while a queue builds, less while it keeps up (so never
    more than the link while the link stays the same). `link_kbps` is the same rate over the newest
    run of deliveries that each waited behind the one before it (sent before that one was
    delivered, less the call's lowest delay), at least two: the link's own rate, None while frames
    do not queue. Unlike `rate_kbps` it never mixes in deliveries spaced by the send rate from
    before a sharp drop (#174). `tail_lost` of the newest `tail_frames` frames (up to `tail`, any
    age within the history) were lost. `held_kbps` bounds the link's rate from above while acks
    are held back: the oldest frame in flight, and the frames sent before it (by `seq`) but acked
    after it was sent (the queue ahead of it), over its age less the call's fastest ack (edge
    clock only). A queue that holds every ack back shows here first, before any delivery does.
    """

    frames: int = 0
    delivered: int = 0
    goodput_kbps: float = 0.0
    loss: float = 0.0
    delay_ms: float | None = None
    recent_ms: float | None = None
    newest_ms: float | None = None
    low_ms: float | None = None
    trend_ms: float | None = None
    carry: float | None = None
    rate_kbps: float | None = None
    link_kbps: float | None = None
    in_flight: int = 0
    held_kbps: float | None = None
    tail_frames: int = 0
    tail_lost: int = 0

    def as_dict(self) -> dict[str, float | int | None]:
        def r(x: float | None) -> float | None:
            return None if x is None else round(x, 2)

        return {
            "frames": self.frames,
            "delivered": self.delivered,
            "goodput_kbps": r(self.goodput_kbps),
            "loss_pct": r(self.loss * 100),
            "delay_ms": r(self.delay_ms),
            "recent_ms": r(self.recent_ms),
            "trend_ms": r(self.trend_ms),
            "in_flight": self.in_flight,
        }


class LinkMeter:
    def __init__(
        self, window_ms: int = HISTORY_MS, timeout_ms: int = TIMEOUT_MS, tail: int = TAIL
    ) -> None:
        self.window_ms = window_ms  # history kept, the longest window a sample may ask for
        self.timeout_ms = timeout_ms
        self.tail = tail
        self.base_delay_ms: int | None = None  # lowest raw delay of the call
        self.base_ack_ms: int | None = None  # fastest ack of the call, send to ack (edge clock)
        self._flight: dict[int, tuple[int, int]] = {}  # seq -> (t_send_ms, nbytes)
        self._audio_tier: dict[int, int] = {}  # seq -> tier, for audio frames in flight
        self._settled: deque[Settled] = deque()

    def sent(self, seq: int, t_send_ms: int, nbytes: int, audio_tier: int | None = None) -> None:
        """A frame left; `audio_tier` is its tier when it carries audio (for `acked`)."""
        self._flight[seq] = (t_send_ms, nbytes)
        if audio_tier is not None:
            self._audio_tier[seq] = audio_tier

    def acked(
        self, seq: int, delivered: bool, t_deliver_ms: int, now_ms: int, tier: int | None = None
    ) -> None:
        """An ack; `tier` is the call's tier now.

        An undelivered audio frame of a lower tier number than `tier` is one the relay dropped on
        purpose after a step down (contract 4.2, `dropped_stale`): it is forgotten, not counted as
        loss, so the shown loss does not jump to 60 % right after a tier change (#177).
        """
        sent = self._flight.pop(seq, None)
        audio_tier = self._audio_tier.pop(seq, None)
        if sent is None:  # unknown, already timed out or duplicate
            return
        if not delivered and tier is not None and audio_tier is not None and audio_tier < tier:
            return
        t_send, nbytes = sent
        delay = t_deliver_ms - t_send if delivered else None
        if delay is not None and (self.base_delay_ms is None or delay < self.base_delay_ms):
            self.base_delay_ms = delay
        if delivered and (self.base_ack_ms is None or now_ms - t_send < self.base_ack_ms):
            self.base_ack_ms = now_ms - t_send
        self._settled.append(Settled(seq, t_send, now_ms, nbytes, delivered, delay))

    def _expire(self, now_ms: int) -> None:
        for seq, (t_send, nbytes) in list(self._flight.items()):
            if now_ms - t_send >= self.timeout_ms:
                del self._flight[seq]
                self._audio_tier.pop(seq, None)
                self._settled.append(Settled(seq, t_send, now_ms, nbytes, False, None))
        while self._settled and self._settled[0].t_settle_ms < now_ms - self.window_ms:
            self._settled.popleft()

    def sample(
        self, now_ms: int, since_ms: int | None = None, window_ms: int | None = None
    ) -> Sample:
        self._expire(now_ms)
        window = min(window_ms or self.window_ms, self.window_ms)
        fresh = [s for s in self._settled if since_ms is None or s.t_send_ms >= since_ms]
        tail = fresh[-self.tail :]
        tail_lost = sum(not s.delivered for s in tail)
        rows = [s for s in fresh if s.t_settle_ms >= now_ms - window]
        if not rows:
            return Sample(in_flight=len(self._flight), tail_frames=len(tail), tail_lost=tail_lost)
        ok = [s for s in rows if s.delivered]
        delays = [
            float(s.delay_ms)
            for s in sorted(ok, key=lambda s: s.t_send_ms)
            if s.delay_ms is not None
        ]
        trend = None
        if len(delays) >= 2:
            half = len(delays) // 2
            trend = fmean(delays[-half:]) - fmean(delays[:half])
        # Send span over delivery span of the newest deliveries: the share of the send rate the
        # link carries. Under 1 a queue builds; a saturated link spaces deliveries by its rate.
        carry = rate = None
        newest = sorted(ok, key=lambda s: s.t_send_ms)[-CARRY:]
        delivered = [s.t_send_ms + (s.delay_ms or 0) for s in newest]
        if len(newest) == CARRY:
            sent_span = newest[-1].t_send_ms - newest[0].t_send_ms
            span = max(delivered) - min(delivered)
            if sent_span > 0 and span > 0:
                carry = sent_span / span
        # The first delivery opens the span; the bits after it fill it. Two deliveries are enough
        # behind a queue: the link spaces them by its rate (89 bytes take 0.9 s at 0.8 kbps).
        rate_span = max(delivered[-RATE:], default=0) - min(delivered[-RATE:], default=0)
        if len(newest) >= 2 and rate_span > 0:
            rate = sum(s.nbytes for s in newest[-RATE:][1:]) * 8 / rate_span
        base = self.base_delay_ms or 0
        link = _queued_rate(newest, delivered, base)
        held = None
        if self._flight and self.base_ack_ms is not None:
            seq, (t_oldest, nbytes) = min(self._flight.items(), key=lambda kv: (kv[1][0], kv[0]))
            age = now_ms - t_oldest - self.base_ack_ms
            # Sent before it (a frame sent in the same millisecond too), acked after it was sent.
            ahead = sum(
                s.nbytes
                for s in self._settled
                if s.delivered and s.seq < seq and s.t_settle_ms > t_oldest
            )
            held = (ahead + nbytes) * 8 / age if age > 0 else None
        return Sample(
            frames=len(rows),
            delivered=len(ok),
            goodput_kbps=sum(s.nbytes for s in ok) * 8 / window,  # 1 kbps = 1 bit/ms
            loss=1 - len(ok) / len(rows),
            delay_ms=median(delays) - base if delays else None,
            recent_ms=median(delays[-RECENT:]) - base if delays else None,
            newest_ms=delays[-1] - base if delays else None,
            low_ms=min(delays) - base if delays else None,
            trend_ms=trend,
            carry=carry,
            rate_kbps=rate,
            link_kbps=link,
            in_flight=len(self._flight),
            held_kbps=held,
            tail_frames=len(tail),
            tail_lost=tail_lost,
        )


def _queued_rate(newest: list[Settled], delivered: list[int], base: int) -> float | None:
    """Payload rate over the newest run (up to `RATE`) of deliveries that each queued behind the
    one before: sent (plus the lowest delay) no later than that one was delivered. Behind a queue
    the link spaces deliveries by its rate; a frame that did not wait is spaced by the send rate."""
    first = len(newest) - 1
    while first > 0 and len(newest) - first < RATE:
        if newest[first].t_send_ms + base > delivered[first - 1]:
            break
        first -= 1
    span = delivered[-1] - delivered[first] if newest else 0
    if len(newest) - first < 2 or span <= 0:
        return None
    return sum(s.nbytes for s in newest[first + 1 :]) * 8 / span
