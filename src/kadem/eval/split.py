"""Pure logic for cutting one long reading of the eval sentences into per-sentence clips (#17).

A speaker reads the 20 sentences of `data/eval/sentences.json` into one phone recording, with a
pause of about 2 s between sentences, and may read a sentence again after a slip.
`scripts/split_eval.py` decodes the file and runs Whisper; here, testable without either:
splitting on silence, scoring a transcript against a sentence, and picking which piece (or two
neighbouring pieces, when a pause inside a sentence was long) becomes which sentence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

from kadem.codecs.audio import VAD_FRAME_S, voiced_mask
from kadem.eval.metrics import normalize

GAP_S = 1.0  # silence at least this long ends a sentence (readers leave ~2 s, commas far less)
MIN_SPEECH_S = 0.3  # a shorter voiced run is a click or a breath, dropped
PAD_S = 0.15  # audio kept around each piece, as audio.trim_silence
MATCH_THRESHOLD = 0.6  # a lower score means the piece is not that sentence
MAX_JOIN = 2  # a sentence may span this many neighbouring pieces


@dataclass(frozen=True)
class Segment:
    start: int  # sample index, inclusive
    end: int  # sample index, exclusive


@dataclass(frozen=True)
class Match:
    sentence_id: str
    first: int  # index of the first piece
    last: int  # index of the last piece (inclusive)
    score: float


def voice_folder(root: Path, voice: str) -> Path:
    """Folder of one speaker's clips (`kadem.eval` reads `<root>/<voice>/`).

    The name must be a plain folder name; `piper-*` is kept for the synthetic placeholders.
    """
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", voice):
        raise ValueError(f"voice name {voice!r}: use letters, digits, '-' or '_' only")
    if voice.lower().startswith("piper-"):
        raise ValueError(f"voice name {voice!r}: 'piper-' is for the Piper placeholders")
    return root / voice


def split_on_silence(
    audio: np.ndarray,
    sr: int,
    gap_s: float = GAP_S,
    min_speech_s: float = MIN_SPEECH_S,
    pad_s: float = PAD_S,
) -> list[Segment]:
    """Voiced stretches separated by at least `gap_s` of silence, padded by `pad_s`."""
    mask = voiced_mask(audio, sr)
    voiced = np.flatnonzero(mask)
    if voiced.size == 0:
        return []
    gap_frames = max(1, round(gap_s / VAD_FRAME_S))
    breaks = np.flatnonzero(np.diff(voiced) > gap_frames)
    starts = np.concatenate(([voiced[0]], voiced[breaks + 1]))
    ends = np.concatenate((voiced[breaks], [voiced[-1]])) + 1  # exclusive, in frames
    win = int(sr * VAD_FRAME_S)
    pad = int(sr * pad_s)
    min_frames = min_speech_s / VAD_FRAME_S
    return [
        Segment(max(0, int(s) * win - pad), min(audio.size, int(e) * win + pad))
        for s, e in zip(starts, ends, strict=True)
        if mask[s:e].sum() >= min_frames
    ]


def text_score(reference: str, heard: str) -> float:
    """0..1 likeness after `metrics.normalize` (numbers spelled out, punctuation dropped)."""
    ref, hyp = " ".join(normalize(reference)), " ".join(normalize(heard))
    if not ref or not hyp:
        return 0.0
    return SequenceMatcher(None, ref, hyp, autojunk=False).ratio()


def match_segments(
    texts: list[str],
    sentences: dict[str, str],
    threshold: float = MATCH_THRESHOLD,
    max_join: int = MAX_JOIN,
) -> list[Match]:
    """Which pieces are which sentence, best score first, each piece and sentence used once.

    Candidates are single pieces and runs of up to `max_join` neighbours (their texts joined).
    On equal scores the later run wins: a sentence read again is read again on purpose.
    Returned in recording order.
    """
    candidates: list[Match] = []
    for first in range(len(texts)):
        for last in range(first, min(first + max_join, len(texts))):
            heard = " ".join(t for t in texts[first : last + 1] if t)
            for sid, ref in sentences.items():
                score = text_score(ref, heard)
                if score >= threshold:
                    candidates.append(Match(sid, first, last, score))
    candidates.sort(key=lambda m: (m.score, m.first, -m.last), reverse=True)
    taken: list[Match] = []
    used_pieces: set[int] = set()
    used_sentences: set[str] = set()
    for m in candidates:
        pieces = set(range(m.first, m.last + 1))
        if m.sentence_id in used_sentences or pieces & used_pieces:
            continue
        taken.append(m)
        used_pieces |= pieces
        used_sentences.add(m.sentence_id)
    return sorted(taken, key=lambda m: m.first)
