"""Pure logic for recording the scenario callers and pre-computing their transcripts (issue #18).

`scripts/record_scenario.py` owns the microphone and Whisper; everything testable without them lives
here: picking which callers to record, reading and writing `data/scenario/transcripts.json`, and
cleaning Whisper output. The load generator reads the transcripts through `load_transcripts`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from difflib import SequenceMatcher
from pathlib import Path

from kadem.codecs.stt import is_hallucination

TRANSCRIPTS_PATH = Path("data/scenario/transcripts.json")
SUSPICIOUS_RATIO = 0.6  # a transcript this unlike the scripted text probably means a misread


def normalize_id(raw: str) -> str:
    """`c05`, `C5` and `5` all name caller c05."""
    s = raw.strip().lower()
    if s.isdigit():
        return f"c{int(s):02d}"
    m = re.fullmatch(r"c(\d+)", s)
    return f"c{int(m.group(1)):02d}" if m else s


def select_ids(
    all_ids: Sequence[str],
    *,
    start: str | None = None,
    stop: str | None = None,
    only: Iterable[str] | None = None,
) -> list[str]:
    """Callers to work on, in scenario order.

    `start`/`stop` bound an inclusive range of the scenario order; `only` is an explicit list.
    Both can be given, then a caller must match both. Unknown ids raise ValueError.
    """
    known = list(all_ids)
    wanted = {normalize_id(i) for i in only} if only is not None else None
    for name, value in (("--from", start), ("--to", stop)):
        if value is not None and normalize_id(value) not in known:
            raise ValueError(f"{name} {value!r}: no such caller")
    if wanted is not None and (unknown := sorted(wanted - set(known))):
        raise ValueError(f"unknown caller ids: {', '.join(unknown)}")
    lo = known.index(normalize_id(start)) if start is not None else 0
    hi = known.index(normalize_id(stop)) if stop is not None else len(known) - 1
    if lo > hi:
        raise ValueError(f"--from {start} comes after --to {stop}")
    return [i for i in known[lo : hi + 1] if wanted is None or i in wanted]


def missing_ids(ids: Iterable[str], wav_of: dict[str, Path], *, force: bool = False) -> list[str]:
    """Ids still to record: those without a WAV yet, or all of them with `force`."""
    return [i for i in ids if force or not wav_of[i].is_file()]


def load_transcripts(path: Path = TRANSCRIPTS_PATH) -> dict[str, str]:
    """`{"c01": "..."}` from transcripts.json; empty when the file is missing or unreadable."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): v.strip() for k, v in raw.items() if isinstance(v, str) and v.strip()}


def save_transcripts(transcripts: dict[str, str], path: Path = TRANSCRIPTS_PATH) -> None:
    """UTF-8, readable Turkish (no \\u escapes), sorted by caller id."""
    ordered = dict(sorted(transcripts.items()))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ordered, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def text_for(caller_id: str, scripted: str, transcripts: dict[str, str]) -> str:
    """Tier-3 text of a caller: its Whisper transcript, else the scripted line from callers.json."""
    return transcripts.get(caller_id) or scripted


def clean_transcript(text: str) -> str | None:
    """Whitespace-normalised Whisper text, or None for silence hallucinations (contract 5)."""
    text = " ".join(text.split())
    return None if is_hallucination(text) else text


def similarity(scripted: str, heard: str) -> float:
    """0..1 text likeness, case- and punctuation-insensitive; low means the read went astray."""

    def words(s: str) -> str:
        s = s.replace("İ", "i").replace("I", "ı").lower()
        return " ".join(re.sub(r"[^\w\s]", " ", s).split())

    return SequenceMatcher(None, words(scripted), words(heard)).ratio()
