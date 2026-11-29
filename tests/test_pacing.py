import asyncio

from kadem.gateway.pacing import fine_timer, now, sleep_until


def test_sleep_until_a_past_deadline_returns_at_once() -> None:
    start = now()
    asyncio.run(sleep_until(start - 1.0))
    assert now() - start < 0.05


def test_sleep_until_waits_for_the_deadline_on_the_fine_clock() -> None:
    with fine_timer():
        start = now()
        asyncio.run(sleep_until(start + 0.03))
        assert now() - start >= 0.03
