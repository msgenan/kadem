import numpy as np
import pytest

from kadem.codecs import anlam
from kadem.codecs.anlam import Prosody
from kadem.codecs.audio import SAMPLE_RATE, resample, to_float, to_int16, trim_silence
from kadem.codecs.prosody import (
    EMPHASIS_STRETCH,
    analyze,
    base_length_scale,
    syllables,
    tts_segments,
)
from kadem.codecs.stt import WHISPER_SR, Transcriber, Word, is_hallucination

SR = SAMPLE_RATE


def voice(seconds: float, f0: float = 200.0, amp: float = 0.3) -> np.ndarray:
    t = np.arange(int(SR * seconds)) / SR
    sig = np.sum([np.sin(2 * np.pi * f0 * k * t) / k for k in range(1, 6)], axis=0)
    return (amp * sig / 2).astype(np.float32)


def silence(seconds: float) -> np.ndarray:
    rng = np.random.default_rng(0)
    return (1e-4 * rng.standard_normal(int(SR * seconds))).astype(np.float32)


# --- audio helpers ---------------------------------------------------------------------------


def test_trim_silence_cuts_leading_silence() -> None:
    clip = np.concatenate([silence(4.0), voice(1.0), silence(0.5)])
    out = trim_silence(clip, SR)
    assert 1.0 <= out.size / SR <= 1.4


def test_trim_silence_returns_empty_on_silence() -> None:
    assert trim_silence(silence(2.0), SR).size == 0


def test_resample_keeps_duration_and_pitch() -> None:
    out = resample(voice(1.0, f0=300.0, amp=0.5), SR, WHISPER_SR)
    assert out.size == WHISPER_SR
    peak_hz = np.argmax(np.abs(np.fft.rfft(out))) * WHISPER_SR / out.size
    assert abs(peak_hz - 300) < 2


def test_int16_round_trip() -> None:
    audio = voice(0.1)
    assert np.allclose(to_float(to_int16(audio).tobytes()), audio, atol=1 / 16000)


# --- prosody ---------------------------------------------------------------------------------


def test_syllables_count_turkish_vowels() -> None:
    assert syllables("İstanbul") == 3
    assert syllables("enkazın") == 3
    assert syllables("112") == 1  # no vowels: at least one


def test_analyze_rate_pitch_energy() -> None:
    text = "bina çöktü üç kişi enkaz altında"  # 12 syllables
    p = analyze(voice(2.0, f0=200.0), SR, text)
    assert p.rate == 60  # 12 syllables / 2 s × 10
    assert abs(p.pitch - round(12 * np.log2(200 / 40))) <= 1
    assert 100 < p.energy < 255
    assert len(p.emphasis) == 6


def test_analyze_survives_the_packet() -> None:
    p = analyze(voice(1.5), SR, "yardım edin lütfen")
    out = anlam.decode(anlam.encode(anlam.AnlamFields(prosody=p, text="yardım edin lütfen")))
    assert out.prosody == p


def test_emphasis_marks_the_loud_word() -> None:
    quiet, loud = voice(0.4, amp=0.05), voice(0.4, amp=0.4)
    audio = np.concatenate([quiet, quiet, loud, quiet])
    timings = [
        Word(w, i * 0.4, (i + 1) * 0.4) for i, w in enumerate(["üç", "kişi", "enkaz", "altında"])
    ]
    p = analyze(audio, SR, "üç kişi enkaz altında", timings)
    assert p.emphasis == (False, False, True, False)


def test_emphasis_without_timings_uses_syllables() -> None:
    # "evet" (2) "evet" (2) "hayır" (2): equal shares, the last third is loud.
    audio = np.concatenate([voice(0.5, amp=0.05), voice(0.5, amp=0.05), voice(0.5, amp=0.4)])
    assert analyze(audio, SR, "evet evet hayır").emphasis == (False, False, True)


def test_short_utterance_has_no_emphasis() -> None:
    assert analyze(voice(0.5), SR, "yardım edin").emphasis == (False, False)


def _words(levels_db: list[float]) -> tuple[np.ndarray, list[Word]]:
    amp = [0.05 * 10 ** (db / 20) for db in levels_db]
    audio = np.concatenate([voice(0.3, amp=a) for a in amp])
    return audio, [Word(f"k{i}", i * 0.3, (i + 1) * 0.3) for i in range(len(amp))]


def test_flat_speech_with_a_loud_onset_has_no_emphasis() -> None:
    # Flat Piper speech: the first word ~5 dB above the rest, others within ±2 dB (PR #33 review).
    audio, timings = _words([5, 1, 4, 2, -1, 3, 1, -2, 0, -1, 0, -2])
    text = " ".join(w.text for w in timings)
    assert not any(analyze(audio, SR, text, timings).emphasis)


def test_emphasis_keeps_only_the_loudest_words() -> None:
    # Six of twelve words 10 dB louder: at most two (one in six) are stressed, the loudest ones.
    audio, timings = _words([10, 0, 11, 0, 10, 0, 12, 0, 10, 0, 10, 0])
    text = " ".join(w.text for w in timings)
    stressed = analyze(audio, SR, text, timings).emphasis
    assert [i for i, s in enumerate(stressed) if s] == [2, 6]


# --- listener side: Piper settings -----------------------------------------------------------


@pytest.mark.parametrize(
    ("rate", "scale"), [(55, 1.0), (44, 1.25), (110, 0.75), (20, 1.5), (0, 1.0)]
)
def test_base_length_scale_follows_rate(rate: int, scale: float) -> None:
    assert base_length_scale(Prosody(rate=rate, pitch=0, energy=0)) == pytest.approx(scale)


def test_base_length_scale_without_prosody() -> None:
    assert base_length_scale(None) == 1.0


def test_tts_segments_stretch_stressed_runs() -> None:
    p = Prosody(rate=44, pitch=30, energy=150, emphasis=(False, False, True, True, False))
    segs = tts_segments("bina çöktü üç kişi içeride", p)
    assert segs == [
        ("bina çöktü", 1.25),
        ("üç kişi", round(1.25 * EMPHASIS_STRETCH, 3)),
        ("içeride", 1.25),
    ]


def test_tts_segments_ignore_mismatched_emphasis() -> None:
    p = Prosody(rate=55, pitch=30, energy=150, emphasis=(True,))
    assert tts_segments("iki kelime", p) == [("iki kelime", 1.0)]


def test_tts_segments_empty_text() -> None:
    assert tts_segments("  ", None) == []


def test_join_runs_cuts_piper_edge_silence() -> None:
    from kadem.codecs.tts import RUN_GAP_S, join_runs

    run = np.concatenate([silence(0.25), voice(0.5), silence(0.25)])  # Piper pads each call
    assert join_runs([run]) is run  # one run: untouched
    out = join_runs([run, run, run])
    speech, gaps = 3 * 0.5, 2 * RUN_GAP_S
    assert speech + gaps <= out.size / SR <= speech + gaps + 6 * 0.05


# --- stt without a model ---------------------------------------------------------------------


class FakeBackend:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls: list[np.ndarray] = []

    def transcribe(self, audio16k: np.ndarray) -> tuple[str, list[Word]]:
        self.calls.append(audio16k)
        return self.text, [Word("merhaba", 0.0, 0.5)]


@pytest.mark.parametrize(
    "text", ["Altyazı M.K.", "altyazı: X", " - ALTYAZI", "İzlediğiniz için teşekkürler.", ""]
)
def test_hallucinations_are_detected(text: str) -> None:
    assert is_hallucination(text)


def test_real_speech_is_not_a_hallucination() -> None:
    assert not is_hallucination("Atatürk caddesinde bina çöktü, altı kişi içeride.")


def test_transcriber_skips_silence_without_calling_whisper() -> None:
    backend = FakeBackend("Altyazı M.K.")
    assert Transcriber(backend).transcribe(to_int16(silence(3.0)).tobytes()) is None
    assert backend.calls == []


def test_transcriber_drops_hallucination() -> None:
    pcm = to_int16(np.concatenate([silence(1.0), voice(1.0)])).tobytes()
    assert Transcriber(FakeBackend("Altyazı M.K.")).transcribe(pcm) is None


def test_transcriber_feeds_whisper_trimmed_16k_speech() -> None:
    backend = FakeBackend("merhaba")
    pcm = to_int16(np.concatenate([silence(4.0), voice(1.0), silence(1.0)])).tobytes()
    result = Transcriber(backend).transcribe(pcm)
    assert result is not None and result.text == "merhaba"
    assert result.audio is not None and result.audio.size / SR < 1.5
    (fed,) = backend.calls
    assert fed.size == round(result.audio.size * WHISPER_SR / SR)


# --- edge cases (tester) ---------------------------------------------------------------------


def test_transcriber_empty_or_click_never_reaches_whisper() -> None:
    backend = FakeBackend("merhaba")
    click = to_int16(np.concatenate([silence(1.0), voice(0.1), silence(1.0)])).tobytes()
    assert Transcriber(backend).transcribe(b"") is None
    assert Transcriber(backend).transcribe(click) is None
    assert backend.calls == []


def test_analyze_empty_audio_does_not_crash() -> None:
    p = analyze(np.zeros(0, dtype=np.float32), SR, "bina çöktü yardım edin")
    assert (p.rate, p.pitch) == (0, 0)
    assert p.emphasis == (False,) * 4


def test_analyze_long_text_still_encodes() -> None:
    text = " ".join(["yardım"] * 300)
    p = analyze(voice(3.0), SR, text)
    assert len(p.emphasis) == 255
    fields = anlam.decode(anlam.encode(anlam.AnlamFields(prosody=p, text=text)))
    assert fields.prosody == p


def test_speech_plan_is_one_call_at_the_callers_pace() -> None:
    from kadem.codecs.tts import speech_plan

    # Stressed words no longer split the call (#171): one run at the base pace.
    p = Prosody(rate=44, pitch=30, energy=150, emphasis=(False, False, True, True, False))
    assert speech_plan("bina çöktü üç kişi içeride", p) == ("bina çöktü üç kişi içeride", 1.25)
    assert speech_plan("iki kelime", None) == ("iki kelime", 1.0)
    assert speech_plan("  ", None) is None


def test_piper_reads_with_lower_phoneme_width_noise() -> None:
    from kadem.codecs.tts import NOISE_W

    assert NOISE_W == 0.6
