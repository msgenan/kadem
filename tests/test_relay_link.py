import random
from typing import Any

from kadem.relay.link import Link, LinkConfig


def make_link(**fields: Any) -> Link:
    return Link(LinkConfig(**fields), random.Random(7))


def test_admission_respects_90_percent_of_link() -> None:
    link = make_link(link_kbps=64)  # 90 % = 57.6 kbps
    assert all(link.try_reserve(f"t1-{i}", 1) for i in range(9))  # 54 kbps
    assert not link.try_reserve("t1-9", 1)  # would be 60 kbps
    assert all(link.try_reserve(f"t2-{i}", 2) for i in range(3))  # 57.3 kbps
    assert not link.try_reserve("t2-3", 2)  # would be 58.4 kbps
    assert link.try_reserve("t3", 3)  # tier 3 reserves nothing
    assert abs(link.reserved_kbps - 57.3) < 1e-9


def test_admission_boundary_is_inclusive() -> None:
    link = make_link(link_kbps=20)  # 90 % = 18 kbps = 3 tier-1 calls exactly
    assert all(link.try_reserve(f"c{i}", 1) for i in range(3))
    assert not link.try_reserve("c3", 1)


def test_tier_change_reuses_own_reservation_and_release_frees() -> None:
    link = make_link(link_kbps=10)  # 9 kbps
    assert link.try_reserve("a", 1)
    assert not link.try_reserve("b", 1)
    assert link.try_reserve("a", 2)  # step down: 1.1 kbps
    assert link.try_reserve("b", 1)  # 7.1 kbps
    assert not link.try_reserve("a", 1)  # step back up would be 12 kbps
    assert link.try_reserve("a", 3)
    link.release("b")
    assert link.try_reserve("a", 1)
    assert link.reserved_kbps == 6.0


def test_lowering_link_keeps_existing_reservations() -> None:
    link = make_link(link_kbps=64)
    assert link.try_reserve("a", 1)
    link.update(0, link_kbps=4)
    assert link.reserved_kbps == 6.0
    assert not link.try_reserve("b", 2)  # 7.1 > 3.6


def test_delivery_time_is_transmit_plus_latency() -> None:
    link = make_link(link_kbps=8, latency_ms=80)  # 8 bits/ms = 1 byte/ms
    out = link.send(1000, 40)
    assert out.delivered and out.t_ms == 1000 + 40 + 80
    # Second frame at the same instant waits behind the first.
    assert link.send(1000, 40).t_ms == 1000 + 80 + 80
    assert link.queued_bytes(1000) == 80
    assert link.queued_bytes(1060) == 20
    assert link.queued_bytes(5000) == 0


def test_overhead_bytes_count_on_the_wire() -> None:
    link = make_link(link_kbps=8, latency_ms=0, overhead_bytes=10)
    assert link.send(0, 40).t_ms == 50
    assert link.wire_bytes(40) == 50


def test_queue_grows_and_drops_when_link_narrows() -> None:
    link = make_link(link_kbps=64, latency_ms=80, queue_ms_max=1500)
    frame = 45  # 45 bytes per 60 ms = 6 kbps, like tier 1
    t = 0
    for _ in range(100):
        out = link.send(t, frame)
        assert out.delivered and out.t_ms - t < 90
        t += 60
    assert link.queued_bytes(t) == 0

    link.update(t, link_kbps=2)  # 2 kbps < 6 kbps offered
    outcomes = []
    for _ in range(200):
        outcomes.append(link.send(t, frame))
        # The queue never holds more than queue_ms_max of data plus one frame.
        assert link.queued_bytes(t) <= 1500 * 2 / 8 + frame
        t += 60
    delivered = [o for o in outcomes if o.delivered]
    dropped = [o for o in outcomes if not o.delivered]
    assert dropped and all(o.reason == "queue" for o in dropped)
    # Delivered frames sit behind at most queue_ms_max of backlog.
    assert max(o.t_ms for o in delivered[-10:]) - t < 1500 + 80 + 300
    # Goodput matches the link rate, about a third of the offered frames.
    assert 0.3 < len(delivered) / len(outcomes) < 0.42


def test_raising_link_drains_queue() -> None:
    link = make_link(link_kbps=1, latency_ms=0, queue_ms_max=10_000)
    for _ in range(10):
        link.send(0, 100)  # 8000 bits queued at 1 bit/ms
    link.update(1000, link_kbps=1000)  # first second drained at the old rate: 1000 bits
    assert link.queued_bytes(1000) == 875
    assert link.queued_bytes(1007) == 0


def test_random_loss_rate() -> None:
    link = make_link(link_kbps=10_000, latency_ms=0, loss_pct=20)
    outs = [link.send(i * 10, 30) for i in range(5000)]
    lost = [o for o in outs if not o.delivered]
    assert all(o.reason == "loss" for o in lost)
    assert 0.18 < len(lost) / len(outs) < 0.22


def test_zero_loss_never_drops() -> None:
    link = make_link(link_kbps=10_000, loss_pct=0)
    assert all(link.send(i * 10, 30).delivered for i in range(1000))


def test_drop_waiting_takes_out_queued_frames_and_moves_the_rest_forward() -> None:
    link = make_link(link_kbps=3, latency_ms=0)  # 45 bytes = 360 bits = 120 ms
    first = link.send(0, 45, key=1)
    assert first.t_ms == 120
    assert [link.send(0, 45, key=k).t_ms for k in (2, 3)] == [240, 360]
    text = link.send(0, 15, key=4)  # 40 ms
    assert text.t_ms == 400
    # At 10 ms frame 1 is on the wire; 2 and 3 have not started.
    dropped, earlier = link.drop_waiting(10, {1, 2, 3})
    assert dropped == [2, 3]
    assert earlier == {4: 240.0}  # 4 now leaves at 160 ms
    assert link.queued_bytes(10) == round((110 + 40) * 3 / 8)
    # A new frame queues behind what is left: 1 (to 120 ms), then 4 (to 160 ms).
    assert link.send(10, 45, key=5).t_ms == 280


def test_drop_waiting_keeps_anonymous_and_unnamed_frames() -> None:
    link = make_link(link_kbps=3, latency_ms=0)
    link.send(0, 45)  # anonymous: never taken out
    link.send(0, 45, key=2)
    link.send(0, 45, key=3)  # not named below
    dropped, earlier = link.drop_waiting(0, {2})
    assert dropped == [2] and earlier == {3: 120.0}


def test_drop_waiting_ignores_frames_already_sent() -> None:
    link = make_link(link_kbps=3, latency_ms=0)
    link.send(0, 45, key=1)
    link.send(0, 45, key=2)
    assert link.drop_waiting(300, {1, 2}) == ([], {})  # both fully on the wire by 240 ms
    assert link.queued_bytes(300) == 0


def test_drop_waiting_after_a_queue_drop_and_a_rate_change() -> None:
    link = make_link(link_kbps=3, latency_ms=0, queue_ms_max=300)
    for k in (1, 2, 3):
        link.send(0, 45, key=k)
    assert link.send(0, 45, key=4).reason == "queue"  # 360 ms wait > 300: never queued
    link.update(60, link_kbps=6)  # 180 bits out by 60 ms; the rest drains at 6 kbps
    dropped, earlier = link.drop_waiting(60, {3, 4})
    assert dropped == [3] and earlier == {}
    assert link.queued_bytes(60) == round((360 - 180 + 360) / 8)
