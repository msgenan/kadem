import random

import pytest

from kadem.relay.capacity import (
    TIER3_KBPS_DEFAULT,
    TIER3_MIN_MS,
    calls_that_fit,
    tier3_rate_kbps,
)
from kadem.relay.link import Link, LinkConfig, Outcome
from kadem.relay.metrics import LinkWindow

# --- window metrics (contract 4.4 `window`) ----------------------------------------------------


def test_empty_window() -> None:
    snap = LinkWindow(2000).snapshot(10_000)
    assert snap == {
        "window_ms": 2000,
        "tx_kbps": 0.0,
        "frames": 0,
        "delivered": 0,
        "dropped": 0,
        "dropped_stale": 0,
        "loss_pct": 0.0,
        "delay_ms_p50": None,
        "payload_bytes_avg": None,
        "payload_bytes_last": None,
        "by_tier": {},
    }


def test_kbps_delay_and_payload_over_the_window() -> None:
    win = LinkWindow(2000)
    # 50 frames of 45 payload bytes (+5 overhead) every 20 ms, each delivered 100 ms later.
    for i in range(50):
        t = 1000 + 20 * i
        win.record(t, 1, 45, 50, Outcome(True, t + 100))
    snap = win.snapshot(2100)  # window (100, 2100]: every arrival and delivery is inside
    assert snap["frames"] == 50 and snap["delivered"] == 50 and snap["dropped"] == 0
    assert snap["tx_kbps"] == pytest.approx(50 * 50 * 8 / 2000)  # wire bytes, overhead included
    assert snap["delay_ms_p50"] == 100
    assert snap["payload_bytes_avg"] == 45.0 and snap["payload_bytes_last"] == 45


def test_deliveries_count_when_they_happen() -> None:
    win = LinkWindow(2000)
    win.record(1000, 1, 40, 40, Outcome(True, 1500))
    early = win.snapshot(1200)  # arrived, not delivered yet
    assert early["frames"] == 1 and early["delivered"] == 0 and early["tx_kbps"] == 0.0
    assert early["delay_ms_p50"] is None
    late = win.snapshot(1500)
    assert late["delivered"] == 1 and late["delay_ms_p50"] == 500


def test_loss_pct_and_median_delay() -> None:
    win = LinkWindow(2000)
    win.record(0, 1, 10, 10, Outcome(True, 80))
    win.record(10, 1, 10, 10, Outcome(True, 110))
    win.record(20, 1, 10, 10, Outcome(True, 320))
    win.record(30, 1, 10, 10, Outcome(False, 30, "queue"))
    snap = win.snapshot(1000)
    assert snap["delivered"] == 3 and snap["dropped"] == 1
    assert snap["loss_pct"] == 25.0
    assert snap["delay_ms_p50"] == 100  # delays 80, 100, 300


def test_payload_last_is_the_latest_arrival() -> None:
    win = LinkWindow(2000)
    win.record(0, 1, 10, 10, Outcome(True, 50))
    win.record(20, 1, 30, 30, Outcome(True, 70))
    snap = win.snapshot(100)
    assert snap["payload_bytes_avg"] == 20.0 and snap["payload_bytes_last"] == 30


def test_by_tier_split() -> None:
    win = LinkWindow(2000)
    for i in range(4):
        win.record(20 * i, 1, 45, 45, Outcome(True, 20 * i + 80))
    win.record(100, 3, 138, 138, Outcome(True, 200))
    snap = win.snapshot(500)
    assert set(snap["by_tier"]) == {"1", "3"}  # no tier-2 frames: absent
    assert snap["by_tier"]["1"]["frames"] == 4 and snap["by_tier"]["1"]["payload_bytes_avg"] == 45
    assert snap["by_tier"]["3"]["payload_bytes_last"] == 138
    assert snap["frames"] == 5


def test_old_frames_age_out() -> None:
    win = LinkWindow(2000)
    win.record(0, 1, 45, 45, Outcome(True, 100))
    win.record(1000, 2, 20, 20, Outcome(True, 1100))
    snap = win.snapshot(2050)  # window (50, 2050]: first arrival out, its delivery in
    assert snap["frames"] == 1 and snap["delivered"] == 2
    snap = win.snapshot(3050)  # window (1050, 3050]: only the second delivery
    assert snap["frames"] == 0 and snap["delivered"] == 1
    assert set(snap["by_tier"]) == {"2"}
    snap = win.snapshot(10_000)
    assert snap["frames"] == 0 and snap["delivered"] == 0 and snap["by_tier"] == {}


def test_window_on_a_real_link_never_exceeds_link_rate() -> None:
    link = Link(LinkConfig(link_kbps=8, latency_ms=50, queue_ms_max=500), random.Random(1))
    win = LinkWindow(2000)
    for t in range(0, 6000, 20):  # 45 B / 20 ms = 18 kbps offered into 8 kbps
        win.record(t, 1, 45, link.wire_bytes(45), link.send(t, 45))
    snap = win.snapshot(6000)
    assert snap["tx_kbps"] <= 8.0 + 0.2
    assert snap["dropped"] > 0 and snap["loss_pct"] > 0
    assert snap["delay_ms_p50"] is not None and snap["delay_ms_p50"] > 50


# --- calls that fit (contract 4.4 `fits`) -------------------------------------------------------


@pytest.mark.parametrize(
    "link_kbps", [0.5, 1, 1.1, 6, 6.67, 10, 11, 12.2, 20, 24.4, 32, 64, 100, 128, 256, 1000]
)
@pytest.mark.parametrize("tier", [1, 2])
def test_fits_agrees_with_admission(link_kbps: float, tier: int) -> None:
    n = calls_that_fit(link_kbps)[str(tier)]
    link = Link(LinkConfig(link_kbps=link_kbps))
    assert all(link.try_reserve(f"c{i}", tier) for i in range(int(n)))
    assert not link.try_reserve("one-more", tier)


def test_fits_values() -> None:
    fits = calls_that_fit(64)
    assert fits == {
        "1": 9,  # 57.6 / 6
        "2": 52,  # 57.6 / 1.1
        "3": 581,  # 64 / 0.11
        "g711": 1,
        "amr": 5,
        "g729": 8,
        "tier3_kbps": TIER3_KBPS_DEFAULT,
    }
    assert calls_that_fit(12.2)["amr"] == 1 and calls_that_fit(16)["g729"] == 2
    assert calls_that_fit(64, tier3_kbps=0.2)["3"] == 320


def test_tier3_rate_uses_measurement_when_there_is_enough() -> None:
    assert tier3_rate_kbps([]) == TIER3_KBPS_DEFAULT
    assert tier3_rate_kbps([(500, TIER3_MIN_MS - 1)]) == TIER3_KBPS_DEFAULT  # too short
    assert tier3_rate_kbps([(0, 60_000)]) == TIER3_KBPS_DEFAULT  # nothing sent yet
    # Two calls pooled: 300 bytes over 20 s = 0.12 kbps.
    assert tier3_rate_kbps([(100, 8_000), (200, 12_000)]) == pytest.approx(0.12)
