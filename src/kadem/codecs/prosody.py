"""Prosody of one utterance: rate, pitch, energy and per-word emphasis (contract section 5).

The caller side measures it from the trimmed utterance and its text; the listener side turns it back
into Piper settings (`length_scale` per run of words). Pure numpy, testable without models.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from kadem.codecs.anlam import Prosody
from kadem.codecs.audio import frame_db, voiced_mask
from kadem.codecs.stt import Word

VOWELS = frozenset("aeıioöuüâîûAEIİOÖUÜÂÎÛ")  # one vowel per syllable in Turkish
F0_MIN, F0_MAX = 70.0, 400.0
PITCH_FRAME_S = 0.04
PITCH_REF_HZ = 40.0
ENERGY_FLOOR_DB = -60.0
# A word is stressed if its level (90th percentile of 10 ms frames) is this much above the
# utterance's median word. Flat Piper speech has its onset word up to ~5.5 dB above the median;
# a word spoken 8 dB louder lands at ~10 dB. At most one word in MAX_STRESS_SHARE is stressed
# (the loudest ones), so a noisy level estimate cannot chop the listener's speech into many runs.
EMPHASIS_DB = 6.0
MAX_STRESS_SHARE = 6
MAX_WORDS = 255  # n_words is a u8

NORMAL_RATE = 55  # syllables per second × 10 for calm Turkish speech
LENGTH_SCALE_MIN, LENGTH_SCALE_MAX = 0.75, 1.5
EMPHASIS_STRETCH = 1.25  # stressed words are spoken this much slower


def words_of(text: str) -> list[str]:
    """The word split that `n_words` and the emphasis bits refer to."""
    return text.split()[:MAX_WORDS]


def syllables(word: str) -> int:
    return max(1, sum(ch in VOWELS for ch in word))


def _clamp_u8(value: float) -> int:
    return max(0, min(255, round(value)))


def mean_pitch(audio: np.ndarray, sr: int) -> float | None:
    """Median F0 over voiced frames by autocorrelation; None if nothing periodic was found."""
    win = int(sr * PITCH_FRAME_S)
    mask = voiced_mask(audio, sr, PITCH_FRAME_S)
    lag_min, lag_max = int(sr / F0_MAX), int(sr / F0_MIN)
    f0s: list[float] = []
    for i in np.flatnonzero(mask):
        frame = audio[i * win : (i + 1) * win].astype(np.float64)
        frame = frame - frame.mean()
        ac = np.fft.irfft(np.abs(np.fft.rfft(frame, 2 * win)) ** 2)[:win]
        if ac[0] <= 0 or lag_max >= win:
            continue
        lag = lag_min + int(np.argmax(ac[lag_min:lag_max]))
        if ac[lag] / ac[0] > 0.3:
            f0s.append(sr / lag)
    return float(np.median(f0s)) if f0s else None


def _word_spans(
    words: Sequence[str], timings: Sequence[Word] | None, duration: float
) -> list[tuple[float, float]]:
    if timings is not None and len(timings) == len(words):
        return [(w.start, w.end) for w in timings]
    # No usable alignment: share the utterance out by syllables.
    total = sum(syllables(w) for w in words)
    spans, t = [], 0.0
    for w in words:
        d = duration * syllables(w) / total
        spans.append((t, t + d))
        t += d
    return spans


def emphasis(
    audio: np.ndarray, sr: int, words: Sequence[str], timings: Sequence[Word] | None = None
) -> tuple[bool, ...]:
    if len(words) < 3:
        return (False,) * len(words)
    levels: list[float] = []
    for start, end in _word_spans(words, timings, audio.size / sr):
        seg = audio[int(start * sr) : max(int(end * sr), int(start * sr) + 1)]
        db = frame_db(seg, sr, 0.01)
        levels.append(float(np.percentile(db, 90)) if db.size else ENERGY_FLOOR_DB)
    median = float(np.median(levels))
    loud = [i for i, level in enumerate(levels) if level >= median + EMPHASIS_DB]
    keep = set(sorted(loud, key=lambda i: levels[i], reverse=True)[: _max_stressed(len(words))])
    return tuple(i in keep for i in range(len(words)))


def _max_stressed(n_words: int) -> int:
    return max(1, -(-n_words // MAX_STRESS_SHARE))


def analyze(
    audio: np.ndarray, sr: int, text: str, timings: Sequence[Word] | None = None
) -> Prosody:
    """Prosody of a trimmed utterance (float audio) and its transcript."""
    words = words_of(text)
    duration = audio.size / sr
    n_syl = sum(syllables(w) for w in words)
    rate = _clamp_u8(10 * n_syl / duration) if duration > 0 else 0
    f0 = mean_pitch(audio, sr)
    pitch = _clamp_u8(12 * math.log2(f0 / PITCH_REF_HZ)) if f0 else 0
    db = frame_db(audio, sr)
    mask = voiced_mask(audio, sr)
    level = float(np.mean(db[mask])) if mask.any() else ENERGY_FLOOR_DB
    energy = _clamp_u8((level - ENERGY_FLOOR_DB) / -ENERGY_FLOOR_DB * 255)
    return Prosody(
        rate=rate, pitch=pitch, energy=energy, emphasis=emphasis(audio, sr, words, timings)
    )


def base_length_scale(prosody: Prosody | None) -> float:
    """Piper `length_scale` (>1 slower) that makes the voice as fast as the caller was."""
    if prosody is None or prosody.rate == 0:
        return 1.0
    return min(LENGTH_SCALE_MAX, max(LENGTH_SCALE_MIN, NORMAL_RATE / prosody.rate))


def tts_segments(text: str, prosody: Prosody | None) -> list[tuple[str, float]]:
    """Runs of words with their Piper `length_scale`: caller's rate, stretched on stressed words."""
    words = words_of(text)
    if not words:
        return []
    base = base_length_scale(prosody)
    stress = prosody.emphasis if prosody and len(prosody.emphasis) == len(words) else ()
    if not any(stress):
        return [(" ".join(words), round(base, 3))]
    runs: list[tuple[list[str], bool]] = []
    for word, stressed in zip(words, stress, strict=True):
        if runs and runs[-1][1] == stressed:
            runs[-1][0].append(word)
        else:
            runs.append(([word], stressed))
    return [(" ".join(ws), round(base * EMPHASIS_STRETCH if s else base, 3)) for ws, s in runs]
