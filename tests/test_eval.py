import json
from pathlib import Path

import numpy as np
import pytest

from kadem.eval.__main__ import (
    SENTENCES,
    SINGLE_VOICE,
    find_recordings,
    from_phone,
    load_sentences,
    resample_stream,
    to_phone,
    wire_bin_bytes,
    wire_bytes,
)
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
    assert len(sentences) == 40
    assert len({s["id"] for s in sentences}) == 40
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


def tone(freq: float, sr: int, seconds: float = 1.0) -> np.ndarray:
    t = np.arange(int(sr * seconds)) / sr
    return (0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def peak_hz(x: np.ndarray, sr: int) -> float:
    spectrum = np.abs(np.fft.rfft(x * np.hanning(x.size)))
    return float(np.argmax(spectrum) * sr / x.size)


def test_resample_stream_matches_one_shot_and_keeps_length() -> None:
    x = tone(440, 24_000, 0.5)
    out = resample_stream(x, 24_000, 8_000)
    assert out.size == x.size // 3
    from kadem.codecs.telephony import StreamResampler

    assert np.allclose(out, StreamResampler(24_000, 8_000).process(x), atol=1e-5)
    assert resample_stream(np.zeros(0, dtype=np.float32), 8_000, 24_000).size == 0


def test_phone_path_is_8k_g711_and_band_limited() -> None:
    speech = tone(1000, 24_000) + tone(6000, 24_000)  # 6 kHz is above the phone band
    phone, law = to_phone(speech, 24_000)
    assert phone.size == 8_000 and len(law) == 8_000  # one mu-law byte per sample: 64 kbps
    assert phone.dtype == np.float32 and np.abs(phone).max() <= 1.0
    assert peak_hz(phone, 8_000) == pytest.approx(1000, abs=2)
    back = from_phone(phone, 24_000)
    assert back.size == 24_000
    spectrum = np.abs(np.fft.rfft(back))
    assert spectrum[6000] < spectrum[1000] / 100  # the 6 kHz tone did not survive the phone leg


def test_wire_bytes_is_the_json_frame_message() -> None:
    import base64
    import json

    from kadem.edge.relay_client import frame

    payloads = [bytes(15), bytes(45)]
    expected = sum(
        len(json.dumps(frame("gw-a-1", i, 2, "audio", p, 1_764_331_200_000)).encode())
        for i, p in enumerate(payloads, 1)
    )
    assert wire_bytes(payloads, 2, "audio") == expected
    assert wire_bytes([], 1, "audio") == 0
    # The header costs more than a small payload: the point of the column.
    one = wire_bytes([bytes(45)], 2, "audio")
    assert one > 2 * len(base64.b64encode(bytes(45)))


def test_markdown_wire_column_and_telephone_labels() -> None:
    def wclip(hyp: str, n: int, wire: int) -> Clip:
        return Clip("a", "s01", "bir iki üç dört", hyp, n, 5.0, wire)

    clips = {
        0: [wclip("bir iki üç", 40000, 0)],
        1: [wclip("bir iki üç", 3750, 9000)],
        2: [wclip("bir iki", 700, 2600)],
        3: [wclip("bir iki üç", 40, 200)],
    }
    rows = [tier_row(t, f"kademe {t}", c) for t, c in clips.items()]
    assert rows[1].wire_bytes_10s == 18000
    md = render_markdown(rows, clips, "not", telephone=True)
    assert "| Kademe | Ne gider | Bayt / 10 sn | Hat üstü bayt / 10 sn | kbps |" in md
    assert "| kaynak | kademe 0 | 80 000 | - | 64,00 |" in md
    assert "| 1 | kademe 1 | 7 500 | 18 000 | 6,00 |" in md
    assert "Telefon sesinde (G.711, 8 kHz) WER %25,0" in md
    assert "telefon sesinden yazılan metin" in md
    assert "kademe 1 18 000, kademe 2 5 200, kademe 3 400 bayt" in md
    # Without wire bytes the old table stays as it was.
    plain = render_markdown(rows[:1], {0: clips[0]}, "not")
    assert "Hat üstü" not in plain


def test_phone_path_odd_length_and_empty() -> None:
    from kadem.codecs.telephony import StreamResampler

    x = tone(440, 24_000, 0.5)[:12_345]  # not a whole number of 20 ms chunks
    out = resample_stream(x, 24_000, 8_000)
    assert np.allclose(out, StreamResampler(24_000, 8_000).process(x), atol=1e-5)
    phone, law = to_phone(np.zeros(0, dtype=np.float32), 24_000)
    assert phone.size == 0 and law == b""
    assert from_phone(phone, 24_000).size == 0


def test_wire_bin_bytes_is_the_binary_frame() -> None:
    from kadem.gateway import frames

    payloads = [bytes(15), bytes(45)]
    expected = sum(len(frames.encode(1, i, 2, "audio", 0, p)) for i, p in enumerate(payloads, 1))
    assert wire_bin_bytes(payloads) == expected == 2 * 9 + 60
    assert wire_bin_bytes([]) == 0


def test_markdown_json_and_binary_wire_columns_side_by_side() -> None:
    def wclip(hyp: str, n: int, wire: int, wire_bin: int) -> Clip:
        return Clip("a", "s01", "bir iki üç dört", hyp, n, 5.0, wire, wire_bin)

    clips = {
        0: [wclip("bir iki üç", 40000, 0, 0)],
        1: [wclip("bir iki üç", 3750, 9000, 2625)],
        2: [wclip("bir iki", 700, 2600, 925)],
        3: [wclip("bir iki üç", 40, 200, 49)],
    }
    rows = [tier_row(t, f"kademe {t}", c) for t, c in clips.items()]
    assert rows[1].wire_bin_bytes_10s == 5250
    md = render_markdown(rows, clips, "not", telephone=True)
    head = "| Bayt / 10 sn | Hat üstü JSON bayt / 10 sn | Hat üstü ikili bayt / 10 sn | kbps |"
    assert head in md
    assert "| kaynak | kademe 0 | 80 000 | - | - | 64,00 |" in md
    assert "| 1 | kademe 1 | 7 500 | 18 000 | 5 250 | 6,00 |" in md
    assert (
        "kademe 1 5 250, kademe 2 1 850, kademe 3 98 bayt (kademe 1'de JSON'dan 3,4 kat az)" in md
    )


def test_markdown_shows_tier_2_at_16_codebooks_as_its_own_row() -> None:
    clips = {
        0: [clip("a", "s01", "bir iki üç dört", 240000)],
        1: [clip("a", "s01", "bir iki üç dört", 3750)],
        2: [clip("a", "s01", "bir iki", 700)],
        4: [clip("a", "s01", "bir iki üç", 1390)],
        3: [clip("a", "s01", "bir iki üç dört", 40)],
    }
    rows = [tier_row(t, f"kademe {t}", c) for t, c in clips.items()]
    md = render_markdown(rows, clips, "not")
    assert "| 2 (16) | kademe 4 | 2 780 |" in md
    assert md.index("| 2 | kademe 2") < md.index("| 2 (16) |") < md.index("| 3 | kademe 3")
    assert "- Kademe 2 geniş (Mimi 16): 10 saniyede 2 780 bayt, WER %25,0" in md
