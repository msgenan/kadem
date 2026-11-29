# pyright: reportMissingImports=false
"""Listener-side speech for tier 3: Piper Turkish reads the utterance text aloud.

The whole utterance is one Piper call at the caller's pace (`prosody.base_length_scale`) with
`noise_w` 0.6: splitting it into runs of words per stress made audible seams, and the default
phoneme-width noise made the dfki voice wobble (#171, option D of the blind test).
Output is PCM s16le, mono, 24 kHz like every other audio in Kadem (contract section 2).
Piper is imported lazily; the voice comes from the Hugging Face cache (`scripts/fetch_models.py`).
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import numpy as np

from kadem.codecs.anlam import Prosody
from kadem.codecs.audio import SAMPLE_RATE, resample, to_int16, trim_silence
from kadem.codecs.prosody import base_length_scale, words_of

PIPER_REPO = "rhasspy/piper-voices"
DEFAULT_VOICE = "tr_TR-dfki-medium"
EDGE_PAD_S = 0.03  # silence kept at each edge of a run of words
RUN_GAP_S = 0.06  # pause between runs (Piper adds 0.2-0.3 s of its own at every call)
NOISE_W = 0.6  # phoneme-width noise; Piper's default 0.8 sounded unsteady (#171)

log = logging.getLogger(__name__)


def voice_files(voice: str) -> tuple[str, str]:
    """The voice's .onnx and .onnx.json in the Hugging Face cache (downloaded if missing)."""
    from huggingface_hub import hf_hub_download

    speaker, quality = voice.split("-")[1:3]
    base = f"{voice[:2]}/{voice.split('-')[0]}/{speaker}/{quality}/{voice}.onnx"
    return hf_hub_download(PIPER_REPO, base), hf_hub_download(PIPER_REPO, base + ".json")


def _ascii_path(path: Any) -> str:
    """espeak-ng cannot open a data dir under a non-ASCII Windows user folder; use its 8.3 name."""
    text = str(path)
    if sys.platform != "win32" or text.isascii():
        return text
    import ctypes

    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(text, buf, len(buf))  # pyright: ignore[reportAttributeAccessIssue]
    if not n:
        log.warning(
            "no 8.3 short name for %r (short names may be disabled on this volume); "
            "espeak-ng will probably fail to open its data. Install under an ASCII path.",
            text,
        )
        return text
    return buf.value


def _espeak_kwargs() -> dict[str, Any]:
    """`espeak_data_dir` for `PiperVoice.load`, only where the default path cannot be opened."""
    if sys.platform != "win32":
        return {}
    from piper.phonemize_espeak import ESPEAK_DATA_DIR

    short = _ascii_path(ESPEAK_DATA_DIR)
    return {} if short == str(ESPEAK_DATA_DIR) else {"espeak_data_dir": short}


class Speaker:
    """Piper voice, loaded on first use."""

    def __init__(self, voice: str = DEFAULT_VOICE) -> None:
        self.voice_name = voice
        self._voice: Any = None

    @property
    def voice(self) -> Any:
        if self._voice is None:
            from piper import PiperVoice

            model, config = voice_files(self.voice_name)
            self._voice = PiperVoice.load(model, config_path=config, **_espeak_kwargs())
        return self._voice

    def synthesize(self, text: str, length_scale: float = 1.0) -> np.ndarray:
        """Float audio at 24 kHz."""
        from piper import SynthesisConfig

        config = SynthesisConfig(length_scale=length_scale, noise_w_scale=NOISE_W)
        chunks = [c.audio_float_array for c in self.voice.synthesize(text, syn_config=config)]
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        audio = np.concatenate(chunks).astype(np.float32)
        return resample(audio, int(self.voice.config.sample_rate), SAMPLE_RATE)

    def speak(self, text: str, prosody: Prosody | None = None) -> bytes:
        """The utterance as PCM s16le at 24 kHz, in one Piper call at the caller's pace."""
        plan = speech_plan(text, prosody)
        if plan is None:
            return b""
        return to_int16(self.synthesize(*plan)).tobytes()


def speech_plan(text: str, prosody: Prosody | None) -> tuple[str, float] | None:
    """The one Piper call for an utterance: its words and `length_scale`, or None if empty."""
    words = words_of(text)
    if not words:
        return None
    return " ".join(words), round(base_length_scale(prosody), 3)


def join_runs(runs: list[np.ndarray], sr: int = SAMPLE_RATE) -> np.ndarray:
    """Concatenate Piper outputs; with several runs, cut each one's edge silence to a short gap."""
    if len(runs) == 1:
        return runs[0]
    gap = np.zeros(int(sr * RUN_GAP_S), dtype=np.float32)
    parts: list[np.ndarray] = []
    for run in runs:
        cut = trim_silence(run, sr, pad_s=EDGE_PAD_S)
        if cut.size:
            parts += [gap, cut] if parts else [cut]
    return np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
