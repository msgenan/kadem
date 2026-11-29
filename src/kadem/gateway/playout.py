"""Receiving gateway's playout (contract 8.4): frames back in `seq` order, then steady 20 ms PCM.

Two pure stages per inbound leg; times are seconds on one monotonic clock, passed in by the caller.

- `Reorder` holds the leg's encoded frames and hands them out in `seq` order, because the Opus and
  Mimi decoders keep state and must see audio in order. A missing `seq` is waited for a little,
  then skipped (the frame was lost; the receiver fills its time with silence). Text frames never
  wait: they are released on arrival and their `seq` counts as received, so audio does not stall
  behind a text frame that the relay queues on its own (4.3).
- `Playout` holds decoded 8 kHz PCM and gives exactly one 20 ms frame per `pull`. After an
  underrun it waits `prebuffer_s` before playing again, which absorbs arrival jitter; in tier 2,
  gated by the sender's VAD (K3), every talk spurt starts so. An empty queue plays soft comfort
  noise, so the line does not sound dead: white noise through a one-pole low-pass, so its treble
  falls like a real line's background instead of hissing (#195). `KADEM_COMFORT_DB` sets its level
  in dBFS (`off` plays digital silence). Decoded audio queued past `max_audio_s` is dropped,
  oldest first, to bound the delay. Queued TTS speech is never cut, and audio that arrives while
  TTS is queued (playing or held) waits behind it whole (#206: a 2-5 s tier 3 read-out would
  otherwise drop the tier 2 audio of the step back). That backlog, at most `max_backlog_s`, raises
  the bound, so it is not dropped when the read-out ends (audio past it is, oldest first), and
  drains in the far side's pauses: while it lasts, quiet 20 ms frames (rms under `quiet_db`) after
  the first `QUIET_KEEP` of a pause are skipped. Tier 1 sends frames through pauses too, so the
  queue alone would never run dry; on a line too noisy for the skip, the cap bounds the delay.
  The whole queue is bounded by `max_s`. Turn-taking (#201): `pull(hold_speech=True)` (the near
  side is speaking) does not start queued TTS speech; audio before it plays up to its first sample,
  then comfort noise, until the hold ends or the speech has waited `max_hold_s`. Speech already
  playing is never paused. Tier 1 (`add(steady=True)`): Opus flows through pauses, so a queue left
  deep (after a burst, or the 0.32 s Mimi frames of a step back to tier 1) would stay deep to the
  end of the call; quiet frames after the first `QUIET_KEEP` of a pause are skipped while the
  queue holds `target_s` (the arriving frame included), so it settles there: one 60 ms Opus frame
  plus a jitter cushion of about `prebuffer_s`.
  Tier cue (`gateway.cue`, off by default): `cue(pcm)` queues a short tone that is mixed over the
  frames `pull` gives, outside the queue, so no bound, cap or quiet skip drops it and it adds no
  delay. It does not start while TTS speech is playing or the near side is speaking (`hold_speech`),
  and TTS speech does not start under it; `pull` counts its frames as speech for the echo gate only
  when queued with `echo=True` (the tier 3 cue, played with TTS), so a tier 1/2 cue does not mute
  the near side.
"""

from __future__ import annotations

import os
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np

from kadem.gateway.leg import FRAME_BYTES, FRAME_MS, SAMPLE_RATE

FRAME_S = FRAME_MS / 1000
REORDER_S = 0.04  # a missing seq is waited for this long, then counted lost (#144: was 80 ms)
REORDER_FRAMES = 16  # ... or until this many later frames are held
PREBUFFER_S = 0.14  # after an underrun, audio waits this long before it plays (Mac Wi-Fi
# to the server delays ~4 % of frames 40-120 ms, p99 ~110 ms; #144 had 60 ms)
TARGET_S = 0.2  # tier 1's queue is drained in pauses down to this, arriving frame included
MAX_AUDIO_S = 0.8  # decoded audio queued beyond this is dropped (over one 320 ms Mimi frame)
MAX_S = 30.0  # bound for queued TTS speech
MAX_HOLD_S = 8.0  # TTS waits at most this long for the near side to stop speaking (#201)
QUIET_DB = -45.0  # a 20 ms frame of decoded audio under this rms (dBFS) is a pause (#206)
QUIET_KEEP = 5  # the first frames of a pause are kept, so words do not run together (#206)
MAX_BACKLOG_S = 2.5  # audio behind TTS kept past `max_audio_s` at most; the rest is dropped (#206)
COMFORT_DB = -70.0  # rms of the comfort noise in dBFS; None plays digital silence (#195: was -62)
COMFORT_POLE = 0.75  # one-pole low-pass on the comfort noise: 2-4 kHz about 9 dB under 0-1 kHz
COMFORT_ENV = "KADEM_COMFORT_DB"

_BYTES_PER_S = SAMPLE_RATE * 2


def comfort_db_from_env(env: Mapping[str, str] | None = None) -> float | None:
    """Comfort noise level from `KADEM_COMFORT_DB`: dBFS, `off` for silence, unset for default."""
    raw = (os.environ if env is None else env).get(COMFORT_ENV, "").strip().lower()
    if not raw:
        return COMFORT_DB
    if raw == "off":
        return None
    try:
        db = float(raw)
    except ValueError:
        db = float("nan")
    if not -200.0 <= db <= 0.0:  # also rejects nan and inf, which would play garbage or full scale
        raise ValueError(f"{COMFORT_ENV} must be a dBFS number up to 0 or 'off', not {raw!r}")
    return db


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
        max_hold_s: float = MAX_HOLD_S,
        quiet_db: float = QUIET_DB,
        max_backlog_s: float = MAX_BACKLOG_S,
        target_s: float = TARGET_S,
    ) -> None:
        self.prebuffer_s = prebuffer_s
        self.max_audio_s = max_audio_s
        self.max_s = max_s
        self.max_hold_s = max_hold_s
        self.max_backlog_s = max_backlog_s
        self.target_s = target_s
        self._quiet = 10 ** (quiet_db / 20) * 32768
        self._quiet_run = 0  # quiet frames in a row at the end of the queued audio
        self._held_since: float | None = None  # when TTS speech at the head started waiting
        self._comfort = 0.0 if comfort_db is None else 10 ** (comfort_db / 20) * 32768
        self._rng = np.random.default_rng(seed)
        self._lp = 0.0  # low-pass state, kept across frames so the noise has no seams
        self._chunks: deque[tuple[bytes, bool]] = deque()  # (pcm, is TTS speech)
        self._head = 0  # bytes of the first chunk already played
        self._bytes = 0
        self._audio_bytes = 0  # queued bytes that are not TTS speech
        self._backlog = 0  # audio bytes allowed past `max_audio_s`: what queued behind TTS
        self._playing = False
        self._since: float | None = None  # when audio arrived in an empty, stopped queue
        self._cues: deque[tuple[bytes, bool]] = deque()  # (cue, counts for the echo gate)
        self._cue_pos = 0  # bytes of the first cue already played
        self.underruns = 0
        self.dropped_bytes = 0
        self.skipped_bytes = 0  # quiet audio skipped to drain a backlog

    @property
    def queued_s(self) -> float:
        return self._bytes / _BYTES_PER_S

    @property
    def playing(self) -> bool:
        return self._playing

    def add(self, pcm: bytes, now: float, *, speech: bool = False, steady: bool = False) -> None:
        """Queue 8 kHz s16le PCM; `speech` marks TTS so the echo gate can follow it.

        `steady`: tier 1 audio, which flows through pauses; its queue drains to `target_s` in them.
        """
        pcm = pcm[: len(pcm) - len(pcm) % 2]
        if not speech:
            pcm = self._skip_quiet(pcm, steady=steady)
        if not pcm:
            return
        if self._bytes == 0 and not self._playing:
            self._since = now
        self._chunks.append((pcm, speech))
        self._bytes += len(pcm)
        if not speech:
            self._audio_bytes += len(pcm)
            bound = round(self.max_audio_s * SAMPLE_RATE) * 2
            if self._bytes > self._audio_bytes:  # TTS is queued: the audio waits behind it whole,
                cap = round(self.max_backlog_s * SAMPLE_RATE) * 2  # (up to `max_backlog_s`)
                self._backlog = min(max(self._backlog, self._bytes - bound), cap)
            elif (excess := self._audio_bytes - bound - self._backlog) > 0:
                self._take(excess)  # no TTS is queued, so this is the oldest audio
                self.dropped_bytes += excess
        excess = self._bytes - round(self.max_s * SAMPLE_RATE) * 2
        if excess > 0:
            self._take(excess)
            self.dropped_bytes += excess

    def cue(self, pcm: bytes, *, echo: bool = True) -> None:
        """Queue a tier cue (8 kHz s16le); one not yet started is replaced by the newer one.

        `echo`: `pull` counts its frames as speech for the echo gate.
        """
        pcm = pcm[: len(pcm) - len(pcm) % 2]
        if not pcm:
            return
        while len(self._cues) > (1 if self._cue_pos else 0):  # keep only one that is playing
            self._cues.pop()
        self._cues.append((pcm, echo))

    def pull(self, now: float, *, hold_speech: bool = False) -> tuple[bytes, bool]:
        """The next 20 ms frame (`FRAME_BYTES`) and whether any of it is TTS speech or an echo cue.

        `hold_speech`: the near side is speaking, so TTS speech that has not started yet waits.
        """
        cueing = bool(self._cues) and (self._cue_pos > 0 or self._cue_may_start(hold_speech))
        pcm, speech = self._pull(now, self._hold(now, hold_speech) or cueing)
        if not cueing:
            return pcm, speech
        echo = self._cues[0][1]
        return self._mix_cue(pcm), speech or echo

    def _cue_may_start(self, hold_speech: bool) -> bool:
        """No TTS speech is part-played and the near side is not speaking."""
        midway = bool(self._chunks) and self._chunks[0][1] and self._head > 0
        return not hold_speech and not midway

    def _mix_cue(self, pcm: bytes) -> bytes:
        cue = self._cues[0][0]
        part = cue[self._cue_pos : self._cue_pos + len(pcm)]
        self._cue_pos += len(part)
        if self._cue_pos >= len(cue):
            self._cues.popleft()
            self._cue_pos = 0
        out = np.frombuffer(pcm, "<i2").astype(np.int32)
        out[: len(part) // 2] += np.frombuffer(part, "<i2")
        return np.clip(out, -32768, 32767).astype("<i2").tobytes()

    def _pull(self, now: float, hold: bool) -> tuple[bytes, bool]:
        if hold and self._speech_next():
            return self._noise(FRAME_BYTES), False
        if not self._playing:
            if self._bytes and self._since is not None and now - self._since >= self.prebuffer_s:
                self._playing = True
            else:
                return self._noise(FRAME_BYTES), False
        pcm, speech = self._take(FRAME_BYTES, before_speech=hold)
        if speech:
            self._held_since = None
        if len(pcm) < FRAME_BYTES and hold and self._speech_next():  # audio up to held speech
            pcm += self._noise(FRAME_BYTES - len(pcm))
        elif len(pcm) < FRAME_BYTES:  # ran dry: pad, stop and prebuffer again
            self._playing = False
            self._since = None
            self.underruns += 1
            pcm += self._noise(FRAME_BYTES - len(pcm))
        return pcm, speech

    def clear(self) -> None:
        self._chunks.clear()
        self._head = self._bytes = self._audio_bytes = self._backlog = 0
        self._playing = False
        self._since = None
        self._held_since = None
        self._cues.clear()
        self._cue_pos = 0

    def _speech_next(self) -> bool:
        """The next byte to play is the first byte of a TTS speech chunk."""
        return bool(self._chunks) and self._chunks[0][1] and self._head == 0

    def _hold(self, now: float, want: bool) -> bool:
        """Whether TTS speech that has not started may wait now (at most `max_hold_s`)."""
        if not want:
            self._held_since = None
            return False
        if self._held_since is None and self._speech_next():
            self._held_since = now
        return self._held_since is None or now - self._held_since < self.max_hold_s

    def _take(self, n: int, *, before_speech: bool = False) -> tuple[bytes, bool]:
        """Up to `n` bytes; with `before_speech`, stop before a TTS chunk that has not started."""
        out = bytearray()
        speech = False
        while len(out) < n and self._chunks:
            chunk, is_speech = self._chunks[0]
            if before_speech and is_speech and self._head == 0:
                break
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
        self._backlog = min(self._backlog, self._audio_bytes)  # shrinks as the queue drains
        return bytes(out), speech

    def _skip_quiet(self, pcm: bytes, *, steady: bool = False) -> bytes:
        """`pcm` without the quiet frames that a backlog (#206) or a deep tier 1 queue lets go."""
        out = bytearray()
        target = round(self.target_s * SAMPLE_RATE) * 2
        no_tts = self._bytes == self._audio_bytes  # with TTS queued, only the backlog drains
        for i in range(0, len(pcm), FRAME_BYTES):
            frame = pcm[i : i + FRAME_BYTES]
            level = np.sqrt(np.mean(np.frombuffer(frame, "<i2").astype(np.float64) ** 2))
            self._quiet_run = self._quiet_run + 1 if level < self._quiet else 0
            if self._quiet_run <= QUIET_KEEP:
                out += frame
            elif self._backlog >= len(frame):
                self._backlog -= len(frame)
                self.skipped_bytes += len(frame)
            elif steady and no_tts and self._audio_bytes + len(out) >= target:
                self.skipped_bytes += len(frame)  # the queue keeps `target_s` without it
            else:
                out += frame
        return bytes(out)

    def _noise(self, n_bytes: int) -> bytes:
        if self._comfort == 0.0:
            return bytes(n_bytes)
        a = COMFORT_POLE
        # y[n] = a*y[n-1] + (1-a)*x[n] has variance (1-a)/(1+a) of x's; scale x so y has `_comfort`
        white = self._rng.normal(0.0, self._comfort * np.sqrt((1 + a) / (1 - a)), n_bytes // 2)
        out = np.empty_like(white)
        y = self._lp
        for i, x in enumerate(white * (1 - a)):
            y = a * y + x
            out[i] = y
        self._lp = y
        return np.clip(np.round(out), -32768, 32767).astype("<i2").tobytes()
