"""Cutting one reading of the eval sentences into per-sentence clips (kadem.eval.split, #17)."""

from pathlib import Path

import numpy as np
import pytest

from kadem.eval.split import match_segments, split_on_silence, text_score, voice_folder

SR = 24_000


def tone(seconds: float) -> np.ndarray:
    t = np.arange(int(SR * seconds)) / SR
    return (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(SR * seconds), dtype=np.float32)


def test_split_on_long_pauses_only():
    # three sentences 2 s apart; the second has a 0.4 s comma pause inside it
    audio = np.concatenate(
        [silence(1), tone(2), silence(2), tone(1), silence(0.4), tone(1), silence(2), tone(1.5)]
    )
    segs = split_on_silence(audio, SR)
    assert len(segs) == 3
    starts = [s.start / SR for s in segs]
    assert starts == pytest.approx([0.85, 5.0 - 0.15, 9.4 - 0.15], abs=0.03)
    assert segs[1].end / SR == pytest.approx(7.4 + 0.15, abs=0.03)


def test_split_drops_clicks_and_silence():
    assert split_on_silence(silence(3), SR) == []
    audio = np.concatenate([tone(0.1), silence(2), tone(1)])
    assert len(split_on_silence(audio, SR)) == 1


def test_text_score_ignores_number_spelling_and_punctuation():
    ref = "Gül Sokak on iki numara, içeride üç kişi kaldı."
    assert text_score(ref, "gül sokak 12 numara içeride 3 kişi kaldı") == 1.0
    assert text_score(ref, "") == 0.0
    assert text_score(ref, "Pendik Kaynarca, acele edin") < 0.6


SENTENCES = {
    "s01": "Bina çöktü, içeride üç kişi kaldı.",
    "s02": "Annem enkaz altında, sesi geliyor.",
    "s03": "İki çocuk yaralı, biri çok kanıyor.",
}


def test_match_keeps_best_reading_and_reports_gaps():
    texts = [
        "Bina çöktü, içeride 3 kişi kaldı.",
        "Annem enkaz altında, sesi gelmiyor.",  # slip
        "Annem enkaz altında, sesi geliyor.",  # read again
        "Bugün hava çok güzel.",  # unrelated
    ]
    matches = match_segments(texts, SENTENCES)
    assert [(m.sentence_id, m.first, m.last) for m in matches] == [("s01", 0, 0), ("s02", 2, 2)]


def test_match_prefers_later_reading_on_tie():
    texts = ["Annem enkaz altında, sesi geliyor.", "Annem enkaz altında, sesi geliyor."]
    assert [m.first for m in match_segments(texts, SENTENCES)] == [1]


def test_match_joins_a_sentence_split_by_a_long_pause():
    texts = ["İki çocuk yaralı,", "biri çok kanıyor.", "Bina çöktü, içeride üç kişi kaldı."]
    matches = match_segments(texts, SENTENCES)
    assert [(m.sentence_id, m.first, m.last) for m in matches] == [("s03", 0, 1), ("s01", 2, 2)]


def test_voice_folder():
    root = Path("recordings/eval")
    assert voice_folder(root, "sahip") == root / "sahip"
    for bad in ("", "../x", "a b", "a/b", "piper-dfki", "-x"):
        with pytest.raises(ValueError):
            voice_folder(root, bad)


def test_match_empty_and_silent_pieces():
    assert match_segments([], SENTENCES) == []
    assert match_segments(["", ""], SENTENCES) == []
