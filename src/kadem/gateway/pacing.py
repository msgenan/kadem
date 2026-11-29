"""20 ms frame pacing on a fine clock.

On Windows `time.monotonic` (and so `loop.time()`) ticks in 15.6 ms steps and timers fire on the
same coarse grid, so a loop that sleeps "until the next 20 ms" on it sends frames 15.6 or 31.3 ms
apart (p95 31 ms measured). Pacing loops take their deadlines on `time.perf_counter` instead, and
the gateway raises the system timer to 1 ms while it runs (`fine_timer`): frame gaps p95 21 ms.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
import time
from collections.abc import Iterator

now = time.perf_counter  # the clock frame deadlines are taken on


async def sleep_until(deadline: float) -> None:
    """Sleep until `deadline` on `now`'s clock (at once if it has passed)."""
    await asyncio.sleep(max(0.0, deadline - now()))


@contextlib.contextmanager
def fine_timer() -> Iterator[None]:
    """1 ms system timer while the block runs (Windows `timeBeginPeriod`); nothing elsewhere."""
    if sys.platform != "win32":
        yield
        return
    import ctypes

    winmm = ctypes.WinDLL("winmm")
    winmm.timeBeginPeriod(1)
    try:
        yield
    finally:
        winmm.timeEndPeriod(1)
