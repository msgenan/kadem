import json
from pathlib import Path

import pytest

from kadem.eval.__main__ import SENTENCES, SINGLE_VOICE, find_recordings, load_sentences
from kadem.eval.metrics import (
    Clip,
    bytes_per_10s,
    corpus_wer,
    normalize,
    number_to_words,
    ordinal_words,
    render_markdown,
    tier_row,
    word_errors,
)


@pytest.mark.parametrize(
    ("n", "words"),
    [
        (0, "sıfır"),
        (7, "yedi"),
        (14, "on dört"),
        (40, "kırk"),
        (100, "yüz"),
        (112, "yüz on iki"),
        (305, "üç yüz beş"),
        (1000, "bin"),
        (2026, "iki bin yirmi altı"),
        (1_250_000, "bir milyon iki yüz elli bin"),
    ],
)
def test_number_to_words(n: int, words: str) -> None:
    assert number_to_words(n) == words


def test_whisper_digits_match_spoken_numbers() -> None:
    # M0: Whisper hears "beşteyiz" as "5'teyiz" and "üç" as "3"; that is not an error.
    assert normalize("5'teyiz, 3 kişi.") == normalize("Beşteyiz üç kişi")
    assert normalize("Gül Sokak 12 numara") == ["gül", "sokak", "on", "iki", "numara"]
    assert normalize("112'yi aradım") == ["yüz", "on", "ikiyi", "aradım"]


@pytest.mark.parametrize(
    ("n", "words"),
    [
        (1, "birinci"),
        (2, "ikinci"),
        (3, "üçüncü"),
        (4, "dördüncü"),
        (6, "altıncı"),
        (9, "dokuzuncu"),
        (10, "onuncu"),
        (14, "on dördüncü"),
        (40, "kırkıncı"),
        (100, "yüzüncü"),
    ],
)
def test_ordinal_words(n: int, words: str) -> None:
    assert ordinal_words(n) == words


def test_whisper_ordinals_match_spoken_ordinals() -> None:
    # Whisper writes "dördüncü katta" as "4. katta"; s05 and s12 say "dördüncü" and "ikinci".
    assert normalize("Kavak Sokak 18, 4. katta") == normalize(
        "Kavak Sokak on sekiz, dördüncü katta"
    )
    assert normalize("Kavak Sokak 18.4. katta") == normalize("Kavak Sokak on sekiz dördüncü katta")
    # A full stop before a capital ends the sentence: still a cardinal.
    assert normalize("Lale Caddesi 27. Annem") == ["lale", "caddesi", "yirmi", "yedi", "annem"]


def test_long_digit_run_does_not_crash() -> None:
    # A phone number from Whisper must not stop a six-minute run with ValueError.
    assert normalize("05321234567") == normalize("sıfır beş üç iki bir iki üç dört beş altı yedi")
    assert normalize("12345678901. kat")[-1] == "kat"


def test_turkish_case_and_apostrophes() -> None:
    assert normalize("IŞIK İSTANBUL Şirinevler'deyiz") == ["ışık", "istanbul", "şirinevlerdeyiz"]
    assert normalize("Kirazlı’da, yapay zekâ!") == ["kirazlıda", "yapay", "zeka"]
    assert normalize("10.000 kişi") == ["on", "bin", "kişi"]


def test_word_errors() -> None:
    assert word_errors([], []) == 0
    assert word_errors(["a", "b", "c"], ["a", "b", "c"]) == 0
    assert word_errors(["a", "b", "c"], ["a", "x", "c"]) == 1  # substitution
    assert word_errors(["a", "b", "c"], ["a", "c"]) == 1  # deletion
    assert word_errors(["a", "b"], ["a", "b", "c", "d"]) == 2  # insertions
    assert word_errors(["a", "b"], []) == 2


def test_corpus_wer_weights_by_reference_words() -> None:
    pairs = [("bir iki üç dört", "bir iki üç dört"), ("beş altı", "beş")]
    assert corpus_wer(pairs) == pytest.approx(1 / 6)
    assert corpus_wer([("Gül Sokak on iki", "gül sokak 12")]) == 0


def test_corpus_wer_matches_jiwer() -> None:
    jiwer = pytest.importorskip("jiwer")
    refs = ["bir iki üç dört beş", "altı yedi sekiz"]
    hyps = ["bir üç dört beş beş", "altı sekiz dokuz on"]
    assert corpus_wer(list(zip(refs, hyps, strict=True))) == pytest.approx(jiwer.wer(refs, hyps))


def test_bytes_per_10s() -> None:
    assert bytes_per_10s(7500, 10.0) == 7500
    assert bytes_per_10s(90, 2.5) == 360
    with pytest.raises(ValueError):
        bytes_per_10s(1, 0)


def clip(voice: str, sid: str, hyp: str, n_bytes: int, seconds: float = 5.0) -> Clip:
    return Clip(voice, sid, "bir iki üç dört", hyp, n_bytes, seconds)


def test_tier_row_and_markdown() -> None:
    clips = {
        0: [clip("a", "s01", "bir iki üç dört", 240000), clip("b", "s01", "bir iki üç", 240000)],
        1: [clip("a", "s01", "bir iki üç dört", 3750), clip("b", "s01", "bir iki 3", 3750)],
        2: [clip("a", "s01", "bir iki", 700), clip("b", "s01", "bir iki üç dört", 700)],
        3: [clip("a", "s01", "bir iki üç dört", 40), clip("b", "s01", "bir iki 3", 40)],
    }
    rows = [tier_row(t, f"kademe {t}", c) for t, c in clips.items()]
    t1 = rows[1]
    assert t1.bytes_10s == 7500
    assert t1.kbps == pytest.approx(6.0)
    assert t1.wer == pytest.approx(1 / 8)
    assert t1.wer_by_voice == {"a": 0, "b": pytest.approx(0.25)}
    assert rows[3].bytes_10s == 80

    md = render_markdown(rows, clips, "not")
    assert "| 1 | kademe 1 | 7 500 | 6,00 | %12,5 | %0,0 | %25,0 |" in md
    assert "Opus'tan 5,4 kat az" in md  # 7500 / 1400
    assert "Opus'tan 94 kat az" in md  # 7500 / 80
    # The deck states Whisper's own error and what each codec adds on top of it.
    assert "Sıkıştırmasız seste WER %12,5" in md
    assert "WER %12,5 (kaynağa göre +0,0 puan)" in md  # Opus = source here
    assert "WER %25,0 (kaynağa göre +12,5 puan)" in md  # Mimi drops two words of eight


def test_sentences_file() -> None:
    sentences = json.loads(SENTENCES.read_text(encoding="utf-8"))
    assert len(sentences) == 20
    assert len({s["id"] for s in sentences}) == 20
    assert all(normalize(s["text"]) for s in sentences)


def test_find_recordings(tmp_path: Path) -> None:
    sentences = load_sentences()
    (tmp_path / "s01.wav").touch()
    (tmp_path / "notes.wav").touch()  # not a sentence id
    (tmp_path / "salih").mkdir()
    (tmp_path / "salih" / "s02.wav").touch()
    (tmp_path / "empty").mkdir()
    found = find_recordings(tmp_path, sentences)
    assert set(found) == {SINGLE_VOICE, "salih"}
    assert set(found[SINGLE_VOICE]) == {"s01"}
    assert set(found["salih"]) == {"s02"}
    assert find_recordings(tmp_path / "missing", sentences) == {}
