"""Tier cue (off by default): a short tone in the receiving phone when the inbound tier changes.

`KADEM_TIER_CUE=1` turns it on; unset or anything else keeps the receiver exactly as without it.
The tier comes from the inbound frames' `tier` field only (no new message): tier 1 and 2 from audio
frames, which arrive in order; tier 3 from tier-3 utterances, the only frames tier 3 sends. Tier
1/2 utterances are ignored, since their tier is the one their audio went in, and a tier-3
utterance within `STALE_S` of a step up from tier 3 is the read part of that step (it is sent
after Whisper, behind the new tier's first audio) and does not count either.

- down (to a lower tier, e.g. 2 -> 3): two short falling beeps;
- up: one short rising sweep.

Both are `TONE_S` long, `LEVEL_DB` rms, 8 kHz. At most one tone per direction every `MIN_GAP_S`, so
a link that swings fast does not rain tones; the tier is still followed. `Playout.cue` plays it.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

import numpy as np

from kadem.gateway.leg import SAMPLE_RATE

ENV = "KADEM_TIER_CUE"
TONE_S = 0.12
LEVEL_DB = -24.0  # rms of the beeps, dBFS
RAMP_S = 0.005  # raised-cosine edges, so the beeps do not click
MIN_GAP_S = 3.0  # at most one tone per direction this often
STALE_S = 4.0  # a tier-3 utterance this soon after a step up from 3 is that step's read part
DOWN_HZ = (880.0, 660.0)  # two beeps, falling
DOWN_BEEP_S = 0.05  # each; a 20 ms gap between them
UP_HZ = (600.0, 1000.0)  # one sweep, rising


def enabled(env: Mapping[str, str] | None = None) -> bool:
    return (os.environ if env is None else env).get(ENV, "").strip() == "1"


def _beep(seconds: float, f0: float, f1: float) -> np.ndarray:
    n = round(seconds * SAMPLE_RATE)
    freq = np.linspace(f0, f1, n)
    wave = np.sin(2 * np.pi * np.cumsum(freq) / SAMPLE_RATE)
    ramp = round(RAMP_S * SAMPLE_RATE)
    edge = 0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, ramp))
    wave[:ramp] *= edge
    wave[-ramp:] *= edge[::-1]
    return wave


def tone(direction: str) -> bytes:
    """The cue for `direction` ("down" or "up"): `TONE_S` of 8 kHz s16le PCM."""
    if direction == "down":
        gap = np.zeros(round((TONE_S - 2 * DOWN_BEEP_S) * SAMPLE_RATE))
        hi, lo = DOWN_HZ
        wave = np.concatenate([_beep(DOWN_BEEP_S, hi, hi), gap, _beep(DOWN_BEEP_S, lo, lo)])
    elif direction == "up":
        wave = _beep(TONE_S, *UP_HZ)
    else:
        raise ValueError(f"direction must be 'down' or 'up', not {direction!r}")
    amp = 10 ** (LEVEL_DB / 20) * 32768 * np.sqrt(2)  # a sine's peak for this rms
    return np.round(wave * amp).astype("<i2").tobytes()


class TierCue:
    """Follows the inbound tier; `frame` says when a cue is due. Times are monotonic seconds."""

    def __init__(self, min_gap_s: float = MIN_GAP_S, stale_s: float = STALE_S) -> None:
        self.min_gap_s = min_gap_s
        self.stale_s = stale_s
        self.tier: int | None = None
        self._last: dict[str, float] = {}  # direction -> when its last tone was due
        self._up_from_3: float | None = None  # when the tier last left tier 3

    def frame(self, kind: str, tier: int, now: float) -> str | None:
        """Take one inbound frame (in decode order); "down", "up" or None (no tone)."""
        if kind == "audio" and tier in (1, 2):
            new = tier
        elif kind == "utterance" and tier == 3:
            if self._up_from_3 is not None and now - self._up_from_3 < self.stale_s:
                return None
            new = 3
        else:
            return None
        old, self.tier = self.tier, new
        if old is None or old == new:
            return None
        if old == 3:
            self._up_from_3 = now
        direction = "down" if new > old else "up"
        last = self._last.get(direction)
        if last is not None and now - last < self.min_gap_s:
            return None
        self._last[direction] = now
        return direction
