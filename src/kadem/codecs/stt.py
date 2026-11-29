# pyright: reportMissingImports=false
"""Local speech recognition for the text side channel (contract sections 3 and 5).

Whisper large-v3-turbo: mlx-whisper on macOS, faster-whisper elsewhere (CUDA when present).
Whisper only ever sees VAD-trimmed speech, and outputs that look like its silence hallucinations
("Altyazı M.K." and friends) are dropped. Model libraries are imported lazily inside the backends.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from kadem.codecs.audio import SAMPLE_RATE, resample, to_float, trim_silence

WHISPER_SR = 16_000
WHISPER_MLX = "mlx-community/whisper-large-v3-turbo"
WHISPER_CT2 = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
LANGUAGE = "tr"
MIN_SPEECH_S = 0.3

# Whisper's Turkish silence hallucinations (subtitle credits, video outros). Contract 5 names
# "Altyazı"; the others are the same failure and no caller says them to 112.
HALLUCINATION_PREFIXES = ("altyazı", "izlediğiniz için", "abone ol")


@dataclass(frozen=True)
class Word:
    text: str
    start: float  # seconds from the start of the trimmed utterance
    end: float


@dataclass(frozen=True)
class Transcript:
    text: str
    words: tuple[Word, ...] = ()
    audio: np.ndarray | None = None  # the trimmed utterance at the input rate, for prosody


def _fold(text: str) -> str:
    return text.replace("İ", "i").replace("I", "ı").lower()


def is_hallucination(text: str) -> bool:
    folded = _fold(text.strip().lstrip("-–—\"'.… "))
    return not folded or folded.startswith(HALLUCINATION_PREFIXES)


class Backend(Protocol):
    def transcribe(self, audio16k: np.ndarray) -> tuple[str, list[Word]]: ...


class MlxBackend:
    def __init__(self, repo: str = WHISPER_MLX) -> None:
        self.repo = repo

    def transcribe(self, audio16k: np.ndarray) -> tuple[str, list[Word]]:
        import mlx_whisper

        result: dict[str, Any] = mlx_whisper.transcribe(
            audio16k,
            path_or_hf_repo=self.repo,
            language=LANGUAGE,
            temperature=0.0,
            condition_on_previous_text=False,
            word_timestamps=True,
        )
        words = [
            Word(w["word"].strip(), float(w["start"]), float(w["end"]))
            for seg in result.get("segments", [])
            for w in seg.get("words", [])
        ]
        return str(result.get("text", "")).strip(), words


class FasterWhisperBackend:
    def __init__(self, repo: str = WHISPER_CT2) -> None:
        if sys.platform == "win32":
            # On Windows ctranslate2 finds cuBLAS/cuDNN only after torch has registered torch/lib.
            try:
                import torch  # noqa: F401
            except ImportError as exc:
                raise RuntimeError(
                    "faster-whisper on Windows needs torch for its CUDA libraries "
                    "(cuBLAS/cuDNN); install it with `uv sync --extra models --extra cuda`"
                ) from exc
        from faster_whisper import WhisperModel

        self.model = WhisperModel(repo, device="auto", compute_type="default")

    def transcribe(self, audio16k: np.ndarray) -> tuple[str, list[Word]]:
        segments, _info = self.model.transcribe(
            audio16k,
            language=LANGUAGE,
            temperature=0.0,
            condition_on_previous_text=False,
            word_timestamps=True,
            vad_filter=False,  # we already trimmed
        )
        text_parts: list[str] = []
        words: list[Word] = []
        for seg in segments:
            text_parts.append(seg.text)
            words += [Word(w.word.strip(), float(w.start), float(w.end)) for w in seg.words or []]
        return "".join(text_parts).strip(), words


def default_backend() -> Backend:
    return MlxBackend() if sys.platform == "darwin" else FasterWhisperBackend()


class Transcriber:
    """Turns one push-to-talk utterance (24 kHz PCM) into text; loads Whisper on first use."""

    def __init__(self, backend: Backend | None = None, sample_rate: int = SAMPLE_RATE) -> None:
        self._backend = backend
        self.sample_rate = sample_rate

    @property
    def backend(self) -> Backend:
        if self._backend is None:
            from kadem.codecs import stt_worker  # imports this module; Whisper runs in a worker

            self._backend = (
                stt_worker.shared_backend() if stt_worker.enabled() else default_backend()
            )
        return self._backend

    def transcribe(self, pcm: bytes | np.ndarray) -> Transcript | None:
        """None when there is no speech or Whisper only hallucinated."""
        audio = to_float(pcm)
        # Measure speech without the VAD padding, or a 20 ms click would pass as 0.32 s.
        if trim_silence(audio, self.sample_rate, pad_s=0).size < MIN_SPEECH_S * self.sample_rate:
            return None
        speech = trim_silence(audio, self.sample_rate)
        text, words = self.backend.transcribe(resample(speech, self.sample_rate, WHISPER_SR))
        if is_hallucination(text):
            return None
        return Transcript(text=text, words=tuple(words), audio=speech)
