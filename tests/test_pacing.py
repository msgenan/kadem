import asyncio
import itertools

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


def test_play_paced_restarts_after_a_stall_instead_of_bursting() -> None:
    import time

    from kadem.gateway.app import FRAME_BYTES, play_paced

    stamps: list[float] = []

    class Leg:
        async def play(self, pcm: bytes) -> None:
            stamps.append(now())
            if len(stamps) == 3:
                time.sleep(0.3)  # the event loop blocked for 15 frames

    asyncio.run(play_paced(Leg(), bytes(FRAME_BYTES * 12)))  # type: ignore[arg-type]
    gaps = [b - a for a, b in itertools.pairwise(stamps[3:])]
    assert min(gaps) > 0.01  # after the stall frames are paced again, not sent back to back
