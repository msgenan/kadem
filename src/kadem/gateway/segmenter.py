"""Streaming speech segmenter (energy VAD) and echo gate for a full-duplex phone leg.

A phone leg has no push-to-talk button. The segmenter cuts continuous audio into utterances
(the job PTT release does on the edge), and cuts long speech into pieces of at most `max_s`
so each one still becomes a text packet (issue #57). The echo gate keeps the far side's
audio, played into the same leg, from being captured as speech.

Pure numpy, no model imports. Audio is processed in fixed 20 ms frames, so the result does
not depend on how the input is chunked. Any sample rate with a whole number of samples per
frame works (8 kHz phone leg, 24 kHz codec rate).
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

import numpy as np

from kadem.codecs.audio import VAD_ABS_DB, VAD_FRAME_S, to_float

ONSET_S = 0.06  # this much voiced audio in a row starts an utterance
HANGOVER_S = 0.5  # ... and this much unvoiced audio in a row ends it
MIN_SPEECH_S = (
    0.3  # less voiced audio than this is a click, dropped (same as codecs.stt.MIN_SPEECH_S)
)
MAX_UTTERANCE_S = 20.0  # longer speech is cut at the quietest frame of its last CUT_SEARCH_S
CUT_SEARCH_S = 1.0
PAD_S = 0.15  # audio kept before the first and after the last voiced frame (as audio.trim_silence)
NOISE_MARGIN_DB = 12.0  # a frame is voiced this far above the noise floor (and above VAD_ABS_DB)
NOISE_RISE_DB_S = 3.0  # the floor follows a rising noise level this fast; it drops at once
NOISE_MIN_DB = -70.0  # digital silence counts as this
NOISE_START_DB = VAD_ABS_DB - NOISE_MARGIN_DB
ECHO_TAIL_S = 0.3  # capture stays muted this long after playback ends (line and PBX delay)


@dataclass(frozen=True)
class Utterance:
    audio: np.ndarray  # float32 mono at the segmenter's sample rate
    start_s: float  # stream time of the first sample
    end_s: float  # stream time just after the last sample
    voiced_s: float
    cut: bool  # ended by the max-length cut; the speech goes on in the next utterance


class Segmenter:
    """Feed PCM with `push`; it returns the utterances that ended. `speaking` is True inside one."""

    def __init__(
        self,
        sample_rate: int,
        *,
        onset_s: float = ONSET_S,
        hangover_s: float = HANGOVER_S,
        min_speech_s: float = MIN_SPEECH_S,
        max_s: float = MAX_UTTERANCE_S,
        cut_search_s: float = CUT_SEARCH_S,
        pad_s: float = PAD_S,
    ) -> None:
        win = sample_rate * VAD_FRAME_S
        if abs(win - round(win)) > 1e-9:
            raise ValueError(f"{sample_rate} Hz has no whole {VAD_FRAME_S * 1000:.0f} ms frame")
        self.sample_rate = sample_rate
        self._win = round(win)
        frames = self._frames_of
        self._onset = max(1, frames(onset_s))
        self._hangover = max(1, frames(hangover_s))
        self._min_speech = frames(min_speech_s)
        self._pad = min(frames(pad_s), self._hangover)
        self._max = max(1, frames(max_s))
        self._search = min(max(1, frames(cut_search_s)), self._max)
        self._rest = np.zeros(0, dtype=np.float32)
        self._t = 0  # frames processed
        self._floor = NOISE_START_DB
        # (frame, dB, voiced) held while idle: the pre-roll of the next utterance
        self._idle: deque[tuple[np.ndarray, float, bool]] = deque(maxlen=self._pad + self._onset)
        self._run = 0  # voiced frames in a row while idle
        self._reset_speech()

    @staticmethod
    def _frames_of(seconds: float) -> int:
        return round(seconds / VAD_FRAME_S)

    def _reset_speech(self) -> None:
        self._speaking = False
        self._start = 0  # frame index of the utterance's first frame
        self._frames: list[np.ndarray] = []
        self._db: list[float] = []
        self._voiced: list[bool] = []
        self._silent = 0  # unvoiced frames in a row at the end

    @property
    def speaking(self) -> bool:
        return self._speaking

    @property
    def pause(self) -> bool:
        """Inside an utterance and the last frame was unvoiced: a gap between words."""
        return self._speaking and self._silent > 0

    def push(self, pcm: bytes | np.ndarray, *, muted: bool = False) -> list[Utterance]:
        """s16le bytes, int16 or float samples in; utterances that ended during this audio out.

        `muted` (the echo gate is shut): the audio is the far side's echo, so it counts as silence,
        is stored as zeros and does not move the noise floor.
        """
        audio = np.concatenate([self._rest, to_float(pcm)])
        n = audio.size // self._win
        self._rest = audio[n * self._win :]
        out: list[Utterance] = []
        for i in range(n):
            done = self._frame(audio[i * self._win : (i + 1) * self._win], muted)
            if done is not None:
                out.append(done)
        return out

    def split(self, lookback_s: float = 0.0) -> Utterance | None:
        """Cut the open utterance now and go on speaking (a tier change, #151).

        The cut is after the quietest frame of the last `lookback_s` (0: right here). Returns the
        part before it; None, and nothing cut, when that part is too short to be an utterance.
        """
        if not self._speaking or not self._frames:
            return None
        lo = max(0, len(self._frames) - self._frames_of(lookback_s))
        keep = lo + int(np.argmin(self._db[lo:])) + 1 if lookback_s > 0 else len(self._frames)
        if self._utterance(keep, cut=True) is None:
            return None
        return self._split_at(keep)

    def flush(self) -> Utterance | None:
        """End of the stream (hangup): close the open utterance, drop the last partial frame."""
        self._rest = np.zeros(0, dtype=np.float32)
        return self._end() if self._speaking else None

    def _frame(self, frame: np.ndarray, muted: bool) -> Utterance | None:
        if muted:
            frame, db, voiced = np.zeros_like(frame), -math.inf, False
        else:
            rms = float(np.sqrt(np.mean(frame.astype(np.float64) ** 2)))
            db = max(NOISE_MIN_DB, 20 * math.log10(max(rms, 1e-9)))
            voiced = db > max(VAD_ABS_DB, self._floor + NOISE_MARGIN_DB)
            self._floor = min(db, self._floor + NOISE_RISE_DB_S * VAD_FRAME_S)
        self._t += 1
        if not self._speaking:
            self._idle.append((frame, db, voiced))
            self._run = self._run + 1 if voiced else 0
            if self._run >= self._onset:
                self._begin()
            return None
        self._frames.append(frame)
        self._db.append(db)
        self._voiced.append(voiced)
        self._silent = 0 if voiced else self._silent + 1
        if self._silent >= self._hangover:
            return self._end()
        if len(self._frames) >= self._max:
            return self._cut()
        return None

    def _begin(self) -> None:
        held = list(self._idle)
        self._speaking = True
        self._start = self._t - len(held)
        self._frames = [f for f, _, _ in held]
        self._db = [d for _, d, _ in held]
        self._voiced = [v for _, _, v in held]
        self._silent = 0
        self._idle.clear()
        self._run = 0

    def _end(self) -> Utterance | None:
        keep = len(self._frames) - self._silent + min(self._pad, self._silent)
        done = self._utterance(keep, cut=False)
        self._idle.extend(
            zip(self._frames[keep:], self._db[keep:], self._voiced[keep:], strict=True)
        )
        self._reset_speech()
        return done

    def _cut(self) -> Utterance | None:
        lo = len(self._frames) - self._search
        return self._split_at(lo + int(np.argmin(self._db[lo:])) + 1)

    def _split_at(self, keep: int) -> Utterance | None:
        """End an utterance after its first `keep` frames; the rest goes on as the next one."""
        done = self._utterance(keep, cut=True)
        self._start += keep
        self._frames = self._frames[keep:]
        self._db = self._db[keep:]
        self._voiced = self._voiced[keep:]
        silent = 0
        for v in reversed(self._voiced):
            if v:
                break
            silent += 1
        self._silent = silent
        return done

    def _utterance(self, keep: int, *, cut: bool) -> Utterance | None:
        voiced = sum(self._voiced[:keep])
        if keep == 0 or voiced < self._min_speech:
            return None
        start_s = self._start * VAD_FRAME_S
        return Utterance(
            audio=np.concatenate(self._frames[:keep]).astype(np.float32),
            start_s=start_s,
            end_s=start_s + keep * VAD_FRAME_S,
            voiced_s=voiced * VAD_FRAME_S,
            cut=cut,
        )


class EchoGate:
    """Mute capture while the far side's audio is played into the same leg, and for a tail after it.

    Feed `Segmenter.push(pcm, muted=not gate.is_open(now))`.

    Turn-taking (#201): the sending leg sets `near_speaking` while its segmenter is inside an
    utterance, and the receiving leg does not start the far side's TTS then (`Playout.pull`), so
    the gate never shuts in the middle of the caller's sentence and cuts it.

    Times are seconds on one monotonic clock (the caller's, injected so tests need no sleeping).
    """

    def __init__(self, tail_s: float = ECHO_TAIL_S) -> None:
        self.tail_s = tail_s
        self._until = -math.inf  # when queued playback ends
        self.near_speaking = False  # this leg's caller is inside an utterance

    def played(self, now: float, duration_s: float) -> None:
        """`duration_s` of audio was handed to the leg at `now` (queued after any still playing)."""
        self._until = max(self._until, now) + duration_s

    def is_open(self, now: float) -> bool:
        return now >= self._until + self.tail_s
