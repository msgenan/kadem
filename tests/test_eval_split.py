"""Cutting one reading of the eval sentences into per-sentence clips (kadem.eval.split, #17)."""

from pathlib import Path

import pytest

from kadem.eval.split import (
    Match,
    align_words,
    clip_bounds,
    pick_sentences,
    text_score,
    voice_folder,
)

SENTENCES = {
    "s01": "Bina çöktü, içeride üç kişi kaldı.",
    "s02": "Annem enkaz altında, sesi geliyor.",
    "s03": "İki çocuk yaralı, biri çok kanıyor.",
}


def heard(text: str) -> list[str]:
    return text.split()


def spans(matches: list[Match]) -> list[tuple[str, int, int]]:
    return [(m.sentence_id, m.first, m.last) for m in matches]


def test_text_score_ignores_number_spelling_and_punctuation():
    ref = "Gül Sokak on iki numara, içeride üç kişi kaldı."
    assert text_score(ref, "gül sokak 12 numara içeride 3 kişi kaldı") == 1.0
    assert text_score(ref, "") == 0.0
    assert text_score(ref, "Pendik Kaynarca, acele edin") < 0.6


def test_align_finds_sentences_read_without_pauses():
    # what Whisper gives for one take with no pause between sentences (digits for numbers)
    words = heard(
        "Bina çöktü, içeride 3 kişi kaldı. Annem enkaz altında, sesi geliyor. "
        "İki çocuk yaralı, biri çok kanıyor."
    )
    assert spans(align_words(words, SENTENCES)) == [("s01", 0, 5), ("s02", 6, 10), ("s03", 11, 16)]


def test_align_keeps_best_reading_and_skips_unrelated_speech():
    words = heard(
        "Bugün hava çok güzel, değil mi? "  # 0-5, unrelated
        "Annem enkaz altında, sesi gelmiyor. "  # 6-10, slip
        "Pardon. Annem enkaz altında, sesi geliyor."  # 11 pardon, 12-16 read again
    )
    assert spans(align_words(words, SENTENCES)) == [("s02", 12, 16)]


def test_align_prefers_later_reading_on_tie():
    words = heard("Annem enkaz altında, sesi geliyor. Annem enkaz altında, sesi geliyor.")
    assert spans(align_words(words, SENTENCES)) == [("s02", 5, 9)]


def test_align_does_not_swallow_the_neighbour_sentence():
    words = heard("İki çocuk yaralı, biri çok kanıyor. Bina çöktü.")
    assert spans(align_words(words, SENTENCES)) == [("s03", 0, 5)]


def test_align_empty():
    assert align_words([], SENTENCES) == []
    assert align_words(["...", "-"], SENTENCES) == []
    assert align_words(heard("Bina çöktü"), {}) == []


def test_clip_bounds_pad_but_stop_at_neighbour_words():
    starts = [0.0, 0.5, 1.0, 1.05, 3.0]
    ends = [0.4, 0.9, 1.04, 1.5, 3.5]
    # padded by 0.15 on both sides when the neighbours are far
    assert clip_bounds(starts, ends, Match("s01", 1, 1, 1.0), 10.0) == pytest.approx((0.4, 1.0))
    # never into the neighbour word, never before 0 or past the end
    assert clip_bounds(starts, ends, Match("s01", 3, 3, 1.0), 10.0) == pytest.approx((1.04, 1.65))
    assert clip_bounds(starts, ends, Match("s01", 0, 0, 1.0), 10.0) == pytest.approx((0.0, 0.5))
    assert clip_bounds(starts, ends, Match("s01", 4, 4, 1.0), 3.6) == pytest.approx((2.85, 3.6))


def test_pick_sentences_is_one_speakers_range():
    sentences = {f"s{i:02d}": f"cümle {i}" for i in range(1, 41)}
    assert list(pick_sentences(sentences, "s21-s40")) == [f"s{i}" for i in range(21, 41)]
    assert list(pick_sentences(sentences, "s01 - s02")) == ["s01", "s02"]
    for bad in ("", "s01", "s00-s20", "s20-s01", "s01-s41"):
        with pytest.raises(ValueError):
            pick_sentences(sentences, bad)


def test_own_range_stops_the_other_speakers_sentence_winning():
    sentences = {
        "s20": "Pendik Kaynarca, Karanfil Sokak elli iki, üç yaralı var, biri baygın, acele edin.",
        "s40": "Başakşehir Şahintepe, Karanfil Sokak otuz sekiz, üç yaralı var, biri baygın, "
        "lütfen acele edin.",
    }
    words = heard("Başakşehir Şahintepe, Karanfil Sokak 38, 3 yaralı var, biri baygın, acele edin.")
    assert text_score(sentences["s20"], " ".join(words)) >= 0.6  # the trap the range avoids
    only_own = pick_sentences(sentences, "s40-s40")
    assert [m.sentence_id for m in align_words(words, only_own)] == ["s40"]


def test_voice_folder():
    root = Path("recordings/eval")
    assert voice_folder(root, "sahip") == root / "sahip"
    for bad in ("", "../x", "a b", "a/b", "piper-dfki", "-x"):
        with pytest.raises(ValueError):
            voice_folder(root, bad)
