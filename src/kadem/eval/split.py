"""Pure logic for cutting one long reading of the eval sentences into per-sentence clips (#17).

A speaker reads their sentences of `data/eval/sentences.json` into one phone recording and may
read a sentence again after a slip. Real readers do not leave clear pauses between sentences, so
the recording is not split on silence: `scripts/split_eval.py` runs Whisper once over the whole
file with word timestamps, and here, testable without Whisper, each sentence is found as the run
of heard words most like it, and that run's time span becomes the clip.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from kadem.eval.metrics import normalize

PAD_S = 0.15  # audio kept around each sentence, as audio.trim_silence (never past a neighbour word)
MATCH_THRESHOLD = 0.6  # a lower score means the words are not that sentence
# Heard words per sentence word: Whisper writes "12" for "on iki", and a slip adds words.
MIN_LEN_RATIO, MAX_LEN_RATIO = 0.4, 1.6


@dataclass(frozen=True)
class Match:
    sentence_id: str
    first: int  # index of the first heard word
    last: int  # index of the last heard word (inclusive)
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


def pick_sentences(sentences: dict[str, str], span: str) -> dict[str, str]:
    """The sentences one speaker read, as an id range like `s01-s20` (inclusive, file order).

    Matching a reading against every speaker's sentences lets similar sentences of the other
    speaker win (s20 against s40), so each recording is matched only against its own range.
    """
    m = re.fullmatch(r"\s*(\w+)\s*-\s*(\w+)\s*", span)
    ids = list(sentences)
    if not m or m[1] not in sentences or m[2] not in sentences:
        raise ValueError(f"sentence range {span!r}: use two ids from the file, e.g. s01-s20")
    first, last = ids.index(m[1]), ids.index(m[2])
    if first > last:
        raise ValueError(f"sentence range {span!r}: the first id comes after the last")
    return {sid: sentences[sid] for sid in ids[first : last + 1]}


def text_score(reference: str, heard: str) -> float:
    """0..1 likeness after `metrics.normalize` (numbers spelled out, punctuation dropped)."""
    return _ratio(" ".join(normalize(reference)), " ".join(normalize(heard)))


def _ratio(ref: str, hyp: str) -> float:
    if not ref or not hyp:
        return 0.0
    return SequenceMatcher(None, ref, hyp, autojunk=False).ratio()


def align_words(
    words: list[str], sentences: dict[str, str], threshold: float = MATCH_THRESHOLD
) -> list[Match]:
    """Which run of heard words is which sentence, best score first, each word and sentence once.

    Candidates are runs of heard words whose length is near the sentence's word count. On equal
    scores the later run wins: a sentence read again is read again on purpose. Returned in
    recording order; sentences with no run above `threshold` are missing.
    """
    refs = {sid: " ".join(normalize(text)) for sid, text in sentences.items()}
    sizes = {sid: len(ref.split()) for sid, ref in refs.items() if ref}
    if not words or not sizes:
        return []
    longest = math.ceil(max(sizes.values()) * MAX_LEN_RATIO)
    candidates: list[Match] = []
    matcher = SequenceMatcher(None, autojunk=False)
    for first in range(len(words)):
        if not normalize(words[first]):
            continue  # a run starts on a real word, not on stray punctuation
        for last in range(first, min(first + longest, len(words))):
            count = last - first + 1
            heard = " ".join(normalize(" ".join(words[first : last + 1])))
            if not heard:
                continue
            matcher.set_seq2(heard)  # the heard side is analysed once per run
            for sid, size in sizes.items():
                if not size * MIN_LEN_RATIO <= count <= size * MAX_LEN_RATIO:
                    continue
                matcher.set_seq1(refs[sid])
                if matcher.quick_ratio() >= threshold and (score := matcher.ratio()) >= threshold:
                    candidates.append(Match(sid, first, last, score))
    candidates.sort(key=lambda m: (m.score, m.first, -m.last), reverse=True)
    taken: list[Match] = []
    used_words: set[int] = set()
    used_sentences: set[str] = set()
    for m in candidates:
        span = set(range(m.first, m.last + 1))
        if m.sentence_id in used_sentences or span & used_words:
            continue
        taken.append(m)
        used_words |= span
        used_sentences.add(m.sentence_id)
    return sorted(taken, key=lambda m: m.first)


def clip_bounds(
    starts: list[float], ends: list[float], m: Match, total_s: float, pad_s: float = PAD_S
) -> tuple[float, float]:
    """Seconds to cut for one match: its words padded by `pad_s`, never into a neighbour word."""
    lo = starts[m.first] - pad_s
    hi = ends[m.last] + pad_s
    if m.first > 0:
        lo = max(lo, ends[m.first - 1])
    if m.last + 1 < len(starts):
        hi = min(hi, starts[m.last + 1])
    return max(0.0, lo), min(total_s, hi)
