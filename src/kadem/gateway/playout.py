"""Receiving gateway's playout (contract 8.4): frames back in `seq` order, then steady 20 ms PCM.

Two pure stages per inbound leg; times are seconds on one monotonic clock, passed in by the caller.

- `Reorder` holds the leg's encoded frames and hands them out in `seq` order, because the Opus and
  Mimi decoders keep state and must see audio in order. A missing `seq` is waited for a little,
  then skipped (the frame was lost; the receiver fills its time with silence). Text frames never
  wait: they are released on arrival and their `seq` counts as received, so audio does not stall
  behind a text frame that the relay queues on its own (4.3).
- `Playout` holds decoded 8 kHz PCM and gives exactly one 20 ms frame per `pull`. After an
  underrun it waits `prebuffer_s` before playing again, which absorbs arrival jitter; with the VAD
  on the sending side (K3) every talk spurt starts this way. An empty queue plays soft comfort
  noise, so the line does not sound dead. Decoded audio queued past `max_audio_s` is dropped,
  oldest first, to bound the delay; queued TTS speech is never cut by it (audio that arrives while
  TTS is queued waits behind it), and the whole queue is bounded by `max_s`.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

from kadem.gateway.leg import FRAME_BYTES, FRAME_MS, SAMPLE_RATE

FRAME_S = FRAME_MS / 1000
REORDER_S = 0.04  # a missing seq is waited for this long, then counted lost (#144: was 80 ms)
REORDER_FRAMES = 16  # ... or until this many later frames are held
PREBUFFER_S = 0.06  # after an underrun, audio waits this long before it plays (#144: was 100 ms)
MAX_AUDIO_S = 0.8  # decoded audio queued beyond this is dropped (over one 320 ms Mimi frame)
MAX_S = 30.0  # bound for queued TTS speech
COMFORT_DB = -62.0  # rms of the comfort noise in dBFS; None plays digital silence

_BYTES_PER_S = SAMPLE_RATE * 2


@dataclass(frozen=True)
class Frame:
    """One relay `frame` of an inbound leg (contract 4.3), payload already decoded from base64."""

    seq: int
    kind: str  # "audio", "intro" or "utterance"
    tier: int
    t_send_ms: int
    payload: bytes


class Reorder:
    """Frames of one leg in `seq` order; late and duplicate frames are dropped."""

    def __init__(self, wait_s: float = REORDER_S, max_frames: int = REORDER_FRAMES) -> None:
        self.wait_s = wait_s
        self.max_frames = max_frames
        self._held: dict[int, tuple[float, Frame]] = {}  # seq -> (arrival time, frame)
        self._passed: set[int] = set()  # text seqs at or above `_next`, already released
        self._next: int | None = None  # the seq expected next; None before the first frame
        self.late = 0  # frames dropped because their seq was already played past
        self.lost = 0  # seqs skipped after waiting

    def push(self, frame: Frame, now: float) -> list[Frame]:
        """Take one arrived frame; return every frame that is now ready, in order.

        A text frame is never late: it needs no decoder state, so it is released even after
        the audio has moved past its seq.
        """
        if frame.seq in self._held or frame.seq in self._passed:
            self.late += 1
            return []
        if frame.kind != "audio":
            if self._next is not None and frame.seq >= self._next:
                self._passed.add(frame.seq)
            return [frame, *self.pop(now)]
        if self._next is not None and frame.seq < self._next:
            self.late += 1
            return []
        self._held[frame.seq] = (now, frame)
        return self.pop(now)

    def pop(self, now: float) -> list[Frame]:
        """Frames ready by `now`: the next seq, or anything that waited `wait_s` for a gap."""
        out: list[Frame] = []
        while self._held:
            self._skip_passed()
            first = min(self._held)
            arrived, frame = self._held[first]
            ready = (
                self._next is None
                or first == self._next
                or now - arrived >= self.wait_s
                or len(self._held) > self.max_frames
            )
            if not ready:
                break
            if self._next is not None and first > self._next:
                self.lost += sum(1 for s in range(self._next, first) if s not in self._passed)
            del self._held[first]
            self._next = first + 1
            out.append(frame)
        self._skip_passed()
        return out

    def _skip_passed(self) -> None:
        if self._next is None:
            return
        while self._next in self._passed:
            self._next += 1
        self._passed = {s for s in self._passed if s >= self._next}


class Playout:
    """8 kHz PCM out in steady 20 ms frames, with a jitter prebuffer and a bounded depth."""

    def __init__(
        self,
        prebuffer_s: float = PREBUFFER_S,
        max_audio_s: float = MAX_AUDIO_S,
        max_s: float = MAX_S,
        comfort_db: float | None = COMFORT_DB,
        seed: int | None = None,
    ) -> None:
        self.prebuffer_s = prebuffer_s
        self.max_audio_s = max_audio_s
        self.max_s = max_s
        self._comfort = 0.0 if comfort_db is None else 10 ** (comfort_db / 20) * 32768
        self._rng = np.random.default_rng(seed)
        self._chunks: deque[tuple[bytes, bool]] = deque()  # (pcm, is TTS speech)
        self._head = 0  # bytes of the first chunk already played
        self._bytes = 0
        self._audio_bytes = 0  # queued bytes that are not TTS speech
        self._playing = False
        self._since: float | None = None  # when audio arrived in an empty, stopped queue
        self.underruns = 0
        self.dropped_bytes = 0

    @property
    def queued_s(self) -> float:
        return self._bytes / _BYTES_PER_S

    @property
    def playing(self) -> bool:
        return self._playing

    def add(self, pcm: bytes, now: float, *, speech: bool = False) -> None:
        """Queue 8 kHz s16le PCM; `speech` marks TTS so the echo gate can follow it."""
        pcm = pcm[: len(pcm) - len(pcm) % 2]
        if not pcm:
            return
        if self._bytes == 0 and not self._playing:
            self._since = now
        self._chunks.append((pcm, speech))
        self._bytes += len(pcm)
        if not speech:
            self._audio_bytes += len(pcm)
            excess = self._audio_bytes - round(self.max_audio_s * SAMPLE_RATE) * 2
            if excess > 0:
                self._drop_audio(excess)
        excess = self._bytes - round(self.max_s * SAMPLE_RATE) * 2
        if excess > 0:
            self._take(excess)
            self.dropped_bytes += excess

    def pull(self, now: float) -> tuple[bytes, bool]:
        """The next 20 ms frame (always `FRAME_BYTES`) and whether any of it is TTS speech."""
        if not self._playing:
            if self._bytes and self._since is not None and now - self._since >= self.prebuffer_s:
                self._playing = True
            else:
                return self._noise(FRAME_BYTES), False
        pcm, speech = self._take(FRAME_BYTES)
        if len(pcm) < FRAME_BYTES:  # ran dry: pad, stop and prebuffer again
            self._playing = False
            self._since = None
            self.underruns += 1
            pcm += self._noise(FRAME_BYTES - len(pcm))
        return pcm, speech

    def clear(self) -> None:
        self._chunks.clear()
        self._head = self._bytes = self._audio_bytes = 0
        self._playing = False
        self._since = None

    def _take(self, n: int) -> tuple[bytes, bool]:
        out = bytearray()
        speech = False
        while len(out) < n and self._chunks:
            chunk, is_speech = self._chunks[0]
            part = chunk[self._head : self._head + n - len(out)]
            out += part
            speech = speech or is_speech
            if not is_speech:
                self._audio_bytes -= len(part)
            self._head += len(part)
            if self._head >= len(chunk):
                self._chunks.popleft()
                self._head = 0
        self._bytes -= len(out)
        return bytes(out), speech

    def _drop_audio(self, n: int) -> None:
        """Drop the oldest `n` bytes of non-speech audio, leaving TTS chunks whole."""
        kept: deque[tuple[bytes, bool]] = deque()
        for i, (chunk, is_speech) in enumerate(self._chunks):
            if i == 0:
                chunk = chunk[self._head :]
            if n > 0 and not is_speech:
                cut = min(n, len(chunk))
                chunk = chunk[cut:]
                n -= cut
                self._bytes -= cut
                self._audio_bytes -= cut
                self.dropped_bytes += cut
            if chunk:
                kept.append((chunk, is_speech))
        self._chunks = kept
        self._head = 0

    def _noise(self, n_bytes: int) -> bytes:
        if self._comfort == 0.0:
            return bytes(n_bytes)
        noise = self._rng.normal(0.0, self._comfort, n_bytes // 2)
        return np.clip(np.round(noise), -32768, 32767).astype("<i2").tobytes()
