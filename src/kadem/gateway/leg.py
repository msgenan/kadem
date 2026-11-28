"""Phone leg: one phone call's audio as the gateway sees it (contract sections 2 and 8.2).

A leg delivers what the caller says as 20 ms frames of 8 kHz signed 16-bit little-endian mono PCM
and accepts PCM to play back to the caller. The AudioSocket leg (`audiosocket.py`) and the fake WAV
phone (`fakephone.py`) both implement it, so the sender and receiver legs never know which one they
talk to.
"""

from collections.abc import AsyncIterator
from typing import Protocol

SAMPLE_RATE = 8_000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 160
FRAME_BYTES = FRAME_SAMPLES * 2  # 320
SILENCE = bytes(FRAME_BYTES)


class PhoneLeg(Protocol):
    @property
    def leg_id(self) -> str:
        """Call id from the PBX (AudioSocket UUID) or a fake phone name."""
        ...

    def frames(self) -> AsyncIterator[bytes]:
        """The caller's audio, `FRAME_BYTES` per item, at the call's pace; ends with the call."""
        ...

    async def play(self, pcm: bytes) -> None:
        """Queue 8 kHz s16le PCM (any whole number of samples) to be heard by the caller."""
        ...

    async def hangup(self) -> None:
        """End the call; `frames()` stops. Safe to call more than once."""
        ...


def split_frames(buffer: bytearray) -> list[bytes]:
    """Remove and return every whole 20 ms frame at the front of `buffer`; a partial frame stays."""
    whole = len(buffer) - len(buffer) % FRAME_BYTES
    out = [bytes(buffer[i : i + FRAME_BYTES]) for i in range(0, whole, FRAME_BYTES)]
    del buffer[:whole]
    return out
