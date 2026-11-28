"""Link measurement from relay acks (contract 4.3): goodput, loss and one-way delay.

Acks are the only input. The delay of a frame is `t_deliver_ms - t_send_ms` (queue wait included,
no return path), a frame acked with `delivered:false` is lost, and a frame with no ack after
`timeout_ms` counts as lost too. Pure logic: every call takes the current time `now_ms`.

Statistics cover the frames settled (acked or timed out) in the last `window_ms` (at most the
meter's own window), so a step in the link shows up as soon as the first acks after it arrive.
`since_ms` narrows them to frames sent after a moment, e.g. a tier change, so the old tier's
frames do not judge the new one.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from statistics import fmean, median

WINDOW_MS = 4000  # longest window a sample may ask for
TIMEOUT_MS = 2500  # the relay acks within queue_ms_max (1500) + latency; later means lost


@dataclass(frozen=True)
class Settled:
    seq: int
    t_send_ms: int
    t_settle_ms: int  # edge time the ack arrived (or the timeout fired)
    nbytes: int
    delivered: bool
    delay_ms: int | None  # None when lost


@dataclass(frozen=True)
class Sample:
    """Link statistics over the window. `delay_ms` and `trend_ms` are None without deliveries.

    `trend_ms` is the mean delay of the newer half of the deliveries (by send time) minus that of
    the older half: positive while a queue builds up, negative while it drains.
    """

    frames: int = 0
    delivered: int = 0
    goodput_kbps: float = 0.0
    loss: float = 0.0
    delay_ms: float | None = None
    trend_ms: float | None = None
    in_flight: int = 0

    def as_dict(self) -> dict[str, float | int | None]:
        def r(x: float | None) -> float | None:
            return None if x is None else round(x, 2)

        return {
            "frames": self.frames,
            "delivered": self.delivered,
            "goodput_kbps": r(self.goodput_kbps),
            "loss_pct": r(self.loss * 100),
            "delay_ms": r(self.delay_ms),
            "trend_ms": r(self.trend_ms),
            "in_flight": self.in_flight,
        }


class LinkMeter:
    def __init__(self, window_ms: int = WINDOW_MS, timeout_ms: int = TIMEOUT_MS) -> None:
        self.window_ms = window_ms
        self.timeout_ms = timeout_ms
        self._flight: dict[int, tuple[int, int]] = {}  # seq -> (t_send_ms, nbytes)
        self._settled: deque[Settled] = deque()

    def sent(self, seq: int, t_send_ms: int, nbytes: int) -> None:
        self._flight[seq] = (t_send_ms, nbytes)

    def acked(self, seq: int, delivered: bool, t_deliver_ms: int, now_ms: int) -> None:
        sent = self._flight.pop(seq, None)
        if sent is None:  # unknown, already timed out or duplicate
            return
        t_send, nbytes = sent
        delay = max(0, t_deliver_ms - t_send) if delivered else None
        self._settled.append(Settled(seq, t_send, now_ms, nbytes, delivered, delay))

    def _expire(self, now_ms: int) -> None:
        for seq, (t_send, nbytes) in list(self._flight.items()):
            if now_ms - t_send >= self.timeout_ms:
                del self._flight[seq]
                self._settled.append(Settled(seq, t_send, now_ms, nbytes, False, None))
        while self._settled and self._settled[0].t_settle_ms < now_ms - self.window_ms:
            self._settled.popleft()

    def sample(
        self, now_ms: int, since_ms: int | None = None, window_ms: int | None = None
    ) -> Sample:
        self._expire(now_ms)
        window = min(window_ms or self.window_ms, self.window_ms)
        rows = [
            s
            for s in self._settled
            if s.t_settle_ms >= now_ms - window and (since_ms is None or s.t_send_ms >= since_ms)
        ]
        if not rows:
            return Sample(in_flight=len(self._flight))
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
        return Sample(
            frames=len(rows),
            delivered=len(ok),
            goodput_kbps=sum(s.nbytes for s in ok) * 8 / window,  # 1 kbps = 1 bit/ms
            loss=1 - len(ok) / len(rows),
            delay_ms=median(delays) if delays else None,
            trend_ms=trend,
            in_flight=len(self._flight),
        )
