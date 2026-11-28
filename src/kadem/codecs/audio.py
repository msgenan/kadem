"""Shared PCM helpers for the tier-3 line: conversion, resampling and an energy VAD.

Pure numpy, no model imports. Audio is mono; float arrays are in [-1, 1].
"""

from __future__ import annotations

import numpy as np

SAMPLE_RATE = 24_000  # contract section 2
VAD_FRAME_S = 0.02
VAD_ABS_DB = -45.0  # a frame quieter than this is never speech
VAD_REL_DB = -25.0  # ... nor one this far below the loudest frame of the clip


def to_float(pcm: bytes | np.ndarray) -> np.ndarray:
    """s16le bytes or an int16 array -> float32 in [-1, 1]."""
    arr = pcm if isinstance(pcm, np.ndarray) else np.frombuffer(pcm, dtype="<i2")
    if arr.dtype == np.int16:
        return arr.astype(np.float32) / 32768.0
    return arr.astype(np.float32)


def to_int16(audio: np.ndarray) -> np.ndarray:
    return (np.clip(audio, -1.0, 32767 / 32768) * 32768).astype(np.int16)


def resample(audio: np.ndarray, sr_from: int, sr_to: int) -> np.ndarray:
    """Band-limited resampling through the FFT (fine for one utterance, a few seconds)."""
    if sr_from == sr_to or audio.size == 0:
        return audio.astype(np.float32)
    n_out = round(audio.size * sr_to / sr_from)
    spec = np.fft.rfft(audio)
    keep = min(spec.size, n_out // 2 + 1)
    out_spec = np.zeros(n_out // 2 + 1, dtype=spec.dtype)
    out_spec[:keep] = spec[:keep]
    return (np.fft.irfft(out_spec, n_out) * (n_out / audio.size)).astype(np.float32)


def frame_db(audio: np.ndarray, sr: int, frame_s: float = VAD_FRAME_S) -> np.ndarray:
    """RMS level of consecutive frames in dBFS (the last partial frame is dropped)."""
    win = max(1, int(sr * frame_s))
    n = audio.size // win
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    frames = audio[: n * win].astype(np.float64).reshape(n, win)
    rms = np.sqrt(np.mean(frames**2, axis=1))
    return (20 * np.log10(np.maximum(rms, 1e-9))).astype(np.float32)


def voiced_mask(audio: np.ndarray, sr: int, frame_s: float = VAD_FRAME_S) -> np.ndarray:
    """One bool per frame: loud enough in absolute terms and relative to the clip's peak."""
    db = frame_db(audio, sr, frame_s)
    if db.size == 0:
        return np.zeros(0, dtype=bool)
    return (db > VAD_ABS_DB) & (db > db.max() + VAD_REL_DB)


def trim_silence(audio: np.ndarray, sr: int, pad_s: float = 0.15) -> np.ndarray:
    """Cut leading and trailing silence; an empty array if there is no speech at all.

    Whisper invents text on silent stretches ("Altyazı M.K."), so it only ever sees this output.
    """
    mask = voiced_mask(audio, sr)
    voiced = np.flatnonzero(mask)
    if voiced.size == 0:
        return audio[:0]
    win = int(sr * VAD_FRAME_S)
    pad = int(sr * pad_s)
    start = max(0, voiced[0] * win - pad)
    end = min(audio.size, (voiced[-1] + 1) * win + pad)
    return audio[start:end]
