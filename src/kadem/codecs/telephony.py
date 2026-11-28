"""Telephone audio for the gateway's phone leg (contract section 2): rates, stream resampler, G.711.

The phone leg is PCM s16le, mono, 8 000 Hz in 20 ms chunks (160 samples, 320 bytes). The gateway
resamples it to 24 kHz for the tier-1/2 encoders and to 16 kHz for Whisper, and resamples decoder or
TTS output back to 8 kHz. `audio.resample` works on a whole clip through the FFT and clicks at chunk
edges, so a live stream goes through `StreamResampler` instead. Pure numpy, no model imports.
"""

from __future__ import annotations

from math import ceil, gcd

import numpy as np

from kadem.codecs.audio import to_float

PHONE_SAMPLE_RATE = 8_000
PHONE_FRAME_S = 0.02
PHONE_FRAME_SAMPLES = 160  # PHONE_SAMPLE_RATE * PHONE_FRAME_S
PHONE_FRAME_BYTES = 320  # s16le

# Windowed-sinc lowpass: zero crossings on each side of the centre (at the lower of the two rates),
# the cutoff as a fraction of that rate's Nyquist (the phone band ends at 3.4 kHz < 0.95 * 4 kHz)
# and the Kaiser window's beta (stopband around -80 dB).
_ZERO_CROSSINGS = 32
_CUTOFF = 0.95
_KAISER_BETA = 8.0


class StreamResampler:
    """Resamples a mono stream chunk by chunk with no seams: the same output as the whole signal.

    Polyphase FIR (up by L, lowpass, down by M), causal: each chunk returns every output sample
    whose input has arrived, so for integer ratios a 160-sample 8 kHz frame always gives 480 samples
    at 24 kHz. The price is a fixed delay of `delay_s` (4 ms at 8 kHz). After N input samples it has
    returned ceil(N * L / M) samples.
    """

    def __init__(self, sr_from: int, sr_to: int) -> None:
        if sr_from <= 0 or sr_to <= 0:
            raise ValueError("sample rates must be positive")
        self.sr_from, self.sr_to = sr_from, sr_to
        g = gcd(sr_from, sr_to)
        self._up, self._down = sr_to // g, sr_from // g
        if self._up == self._down:
            self._taps = np.ones((1, 1), dtype=np.float32)
            self.delay_s = 0.0  # a plain copy, no filter
        else:
            self._taps = _polyphase(self._up, self._down)
            self.delay_s = _ZERO_CROSSINGS / min(sr_from, sr_to)
        self._hist = np.zeros(self._taps.shape[1] - 1, dtype=np.float32)
        self._n_in = 0  # input samples consumed so far
        self._n_out = 0  # output samples returned so far

    def process(self, chunk: bytes | np.ndarray) -> np.ndarray:
        """s16le bytes, int16 or float samples in; float32 at `sr_to` out (possibly empty)."""
        x = to_float(chunk)
        if x.size == 0:
            return np.zeros(0, dtype=np.float32)
        buf = np.concatenate([self._hist, x])
        start = self._n_in - self._hist.size  # input index of buf[0]
        self._n_in += x.size
        n_end = ceil(self._n_in * self._up / self._down)
        n = np.arange(self._n_out, n_end, dtype=np.int64)
        self._n_out = n_end
        self._hist = buf[buf.size - self._hist.size :]
        if n.size == 0:
            return np.zeros(0, dtype=np.float32)
        pos = n * self._down
        phase, newest = pos % self._up, pos // self._up - start
        k = np.arange(self._taps.shape[1], dtype=np.int64)
        window = buf[newest[:, None] - k[None, :]]  # newest input first, matching the tap order
        return np.einsum("ij,ij->i", window, self._taps[phase]).astype(np.float32)

    def reset(self) -> None:
        """Forget the stream (a new call): the next chunk starts from silence."""
        self._hist[:] = 0
        self._n_in = self._n_out = 0


def _polyphase(up: int, down: int) -> np.ndarray:
    """Taps per phase, shape (up, K): output phase p uses h[p], h[p + up], h[p + 2 up], ..."""
    factor = max(up, down)
    half = _ZERO_CROSSINGS * factor
    t = np.arange(-half, half + 1, dtype=np.float64)
    cutoff = _CUTOFF / factor  # of the upsampled rate's Nyquist
    h = cutoff * np.sinc(cutoff * t) * np.kaiser(t.size, _KAISER_BETA) * up
    k = ceil(h.size / up)
    h = np.concatenate([h, np.zeros(k * up - h.size)])
    return h.reshape(k, up).T.astype(np.float32).copy()


# --- G.711 (ITU-T G.711, the classic Sun g711.c algorithm) ----------------------------------------
# AudioSocket hands over signed linear PCM, so the live gateway does not need these; they let tests
# and the eval simulate what a telephone network does to the audio before it reaches the gateway.

_ULAW_BIAS = 0x84
_ULAW_CLIP = 8_159  # of the 14-bit magnitude
_ULAW_SEG_END = np.array([0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF, 0x1FFF], dtype=np.int32)
_ALAW_SEG_END = np.array([0x1F, 0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF], dtype=np.int32)


def _int16(pcm: bytes | np.ndarray) -> np.ndarray:
    if isinstance(pcm, np.ndarray):
        if pcm.dtype != np.int16:
            raise TypeError("G.711 encodes int16 samples")
        return pcm.astype(np.int32)
    return np.frombuffer(pcm, dtype="<i2").astype(np.int32)


def ulaw_encode(pcm: bytes | np.ndarray) -> bytes:
    """s16le bytes or int16 samples -> one mu-law byte per sample (silence is 0xFF)."""
    x = _int16(pcm) >> 2  # 14-bit, as in g711.c
    neg = x < 0
    mag = np.minimum(np.where(neg, -x, x), _ULAW_CLIP) + (_ULAW_BIAS >> 2)
    seg = np.searchsorted(_ULAW_SEG_END, mag).astype(np.int32)
    uval = np.where(seg >= 8, 0x7F, (seg << 4) | ((mag >> (seg + 1)) & 0x0F))
    return (uval ^ np.where(neg, 0x7F, 0xFF)).astype(np.uint8).tobytes()


def ulaw_decode(data: bytes) -> np.ndarray:
    """mu-law bytes -> int16 samples."""
    c = ~np.frombuffer(data, dtype=np.uint8).astype(np.int32) & 0xFF
    exp, mant = (c >> 4) & 0x07, c & 0x0F
    mag = (((mant << 3) + _ULAW_BIAS) << exp) - _ULAW_BIAS
    return np.where(c & 0x80, -mag, mag).astype(np.int16)


def alaw_encode(pcm: bytes | np.ndarray) -> bytes:
    """s16le bytes or int16 samples -> one A-law byte per sample (silence is 0xD5)."""
    x = _int16(pcm) >> 3
    neg = x < 0
    mask = np.where(neg, 0x55, 0xD5)
    mag = np.where(neg, -x - 1, x)
    seg = np.searchsorted(_ALAW_SEG_END, mag).astype(np.int32)
    shift = np.where(seg < 2, 1, seg)
    aval = (seg << 4) | ((mag >> shift) & 0x0F)
    aval = np.where(seg >= 8, 0x7F, aval)
    return (aval ^ mask).astype(np.uint8).tobytes()


def alaw_decode(data: bytes) -> np.ndarray:
    """A-law bytes -> int16 samples."""
    a = np.frombuffer(data, dtype=np.uint8).astype(np.int32) ^ 0x55
    seg = (a & 0x70) >> 4
    t = ((a & 0x0F) << 4) + np.where(seg == 0, 8, 0x108)
    t = t << np.maximum(seg - 1, 0)
    return np.where(a & 0x80, t, -t).astype(np.int16)
