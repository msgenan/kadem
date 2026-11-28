"""Telephone audio helpers (contract section 2): streaming resampler, G.711, 8 kHz text channel."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pytest

from kadem.codecs import anlam
from kadem.codecs.anlam import Location
from kadem.codecs.audio import SAMPLE_RATE
from kadem.codecs.stt import Transcriber, Transcript, Word
from kadem.codecs.telephony import (
    PHONE_FRAME_BYTES,
    PHONE_FRAME_SAMPLES,
    PHONE_SAMPLE_RATE,
    StreamResampler,
    alaw_decode,
    alaw_encode,
    ulaw_decode,
    ulaw_encode,
)
from kadem.edge.meaning import TextChannel, utterance_fields

RATES = [(8_000, 24_000), (24_000, 8_000), (8_000, 16_000), (16_000, 8_000), (22_050, 8_000)]


def sine(freq: float, seconds: float, sr: int, amp: float = 0.5) -> np.ndarray:
    t = np.arange(int(sr * seconds)) / sr
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def chunked(r: StreamResampler, x: np.ndarray, sizes: list[int]) -> np.ndarray:
    out, i, k = [], 0, 0
    while i < x.size:
        n = sizes[k % len(sizes)]
        out.append(r.process(x[i : i + n]))
        i, k = i + n, k + 1
    return np.concatenate(out)


def snr_db(ref: np.ndarray, got: np.ndarray) -> float:
    return float(10 * np.log10(np.mean(ref**2) / np.mean((got - ref) ** 2)))


def test_phone_frame_constants_follow_contract() -> None:
    assert PHONE_SAMPLE_RATE == 8_000
    assert PHONE_FRAME_SAMPLES == 160 and PHONE_FRAME_BYTES == 320


@pytest.mark.parametrize(("sr_from", "sr_to"), RATES)
def test_output_length_is_exact_for_any_chunking(sr_from: int, sr_to: int) -> None:
    x = np.random.default_rng(1).standard_normal(4_001).astype(np.float32) * 0.1
    for sizes in ([1], [7, 0, 333], [160], [4_001]):
        out = chunked(StreamResampler(sr_from, sr_to), x, sizes)
        assert out.size == -(-x.size * sr_to // sr_from)  # ceil(N * sr_to / sr_from)


@pytest.mark.parametrize(("sr_from", "sr_to"), RATES)
def test_chunked_output_equals_whole_signal(sr_from: int, sr_to: int) -> None:
    x = np.random.default_rng(2).standard_normal(5_000).astype(np.float32) * 0.1
    whole = StreamResampler(sr_from, sr_to).process(x)
    parts = chunked(StreamResampler(sr_from, sr_to), x, [7, 1, 160, 333, 0, 999])
    np.testing.assert_allclose(parts, whole, atol=1e-6)


def test_phone_frame_gives_whole_frames_upstream() -> None:
    up, whisper = StreamResampler(8_000, SAMPLE_RATE), StreamResampler(8_000, 16_000)
    frame = (sine(440, 0.02, 8_000) * 32767).astype(np.int16).tobytes()
    assert len(frame) == PHONE_FRAME_BYTES
    for _ in range(5):
        assert up.process(frame).size == 480
        assert whisper.process(frame).size == 320


@pytest.mark.parametrize(("sr_from", "sr_to"), [(8_000, 24_000), (24_000, 8_000), (8_000, 16_000)])
def test_tone_keeps_its_frequency(sr_from: int, sr_to: int) -> None:
    out = StreamResampler(sr_from, sr_to).process(sine(1_000, 1.0, sr_from))
    spectrum = np.abs(np.fft.rfft(out[sr_to // 10 :] * np.hanning(out.size - sr_to // 10)))
    peak_hz = np.argmax(spectrum) * sr_to / (out.size - sr_to // 10)
    assert abs(peak_hz - 1_000) < 5
    assert np.max(np.abs(out[sr_to // 10 :])) == pytest.approx(0.5, abs=0.01)  # unity gain


@pytest.mark.parametrize("freq", [300, 1_000, 3_400])  # the telephone band
def test_round_trip_8k_24k_8k(freq: float) -> None:
    x = sine(freq, 1.0, 8_000)
    up, down = StreamResampler(8_000, 24_000), StreamResampler(24_000, 8_000)
    y = down.process(up.process(x))
    assert y.size == x.size
    lag = round((up.delay_s + down.delay_s) * 8_000)
    skip = 400  # the filter's start-up from silence
    assert snr_db(x[skip : x.size - lag], y[skip + lag :]) > 50


def test_reset_starts_a_new_stream() -> None:
    x = sine(500, 0.1, 8_000)
    r = StreamResampler(8_000, 24_000)
    first = r.process(x)
    r.process(x[:77])
    r.reset()
    np.testing.assert_allclose(r.process(x), first, atol=1e-6)


def test_same_rate_passes_through_and_bad_rates_fail() -> None:
    x = sine(500, 0.05, 8_000)
    same = StreamResampler(8_000, 8_000)
    np.testing.assert_array_equal(same.process(x), x)
    assert same.delay_s == 0.0  # no filter, no delay for callers aligning on delay_s
    assert StreamResampler(8_000, 24_000).process(b"").size == 0
    with pytest.raises(ValueError):
        StreamResampler(0, 8_000)


# --- G.711 -------------------------------------------------------------------------------------

ALL = np.arange(-32768, 32768).astype(np.int16)
# Reference code points from ITU-T G.711 (Sun g711.c, the same tables as CPython's audioop).
POINTS = np.array([0, -1, 1, 100, -100, 1000, -1000, 8000, -8000, 32767, -32768], dtype=np.int16)
ULAW = [255, 126, 255, 242, 114, 206, 78, 160, 32, 128, 0]
ALAW = [213, 85, 213, 211, 83, 250, 122, 138, 10, 170, 42]


def test_g711_known_code_points_and_silence() -> None:
    assert list(ulaw_encode(POINTS)) == ULAW
    assert list(alaw_encode(POINTS)) == ALAW
    assert ulaw_encode(np.zeros(160, np.int16)) == b"\xff" * 160
    assert alaw_encode(np.zeros(160, np.int16)) == b"\xd5" * 160
    assert ulaw_decode(b"\xff").tolist() == [0]
    assert ulaw_decode(b"\x80\x00").tolist() == [32124, -32124]
    assert alaw_decode(b"\xd5").tolist() == [8]


G711 = [(ulaw_encode, ulaw_decode), (alaw_encode, alaw_decode)]


@pytest.mark.parametrize(("encode", "decode"), G711)
def test_g711_round_trip_error_bound(
    encode: Callable[[bytes | np.ndarray], bytes], decode: Callable[[bytes], np.ndarray]
) -> None:
    data = encode(ALL)
    assert len(data) == ALL.size and len(set(data)) >= 255  # mu-law never emits 0x7F (minus zero)
    x = ALL.astype(np.int64)
    err = np.abs(decode(data).astype(np.int64) - x)
    small = np.abs(x) <= 256
    assert err[small].max() <= 12  # fine steps near zero
    assert (err[~small] / np.abs(x[~small])).max() <= 0.051  # about 5 % above that
    assert encode(ALL.tobytes()) == data  # s16le bytes in, same codes
    tone = (sine(1_000, 1.0, 8_000) * 32767 / 2).astype(np.int16)
    assert snr_db(tone.astype(np.float64), decode(encode(tone)).astype(np.float64)) > 35


def test_g711_rejects_float_samples() -> None:
    with pytest.raises(TypeError):
        ulaw_encode(np.zeros(4, dtype=np.float32))


# --- 8 kHz text channel (the sending gateway transcribes its phone leg) ------------------------

TEXT = "Atatürk Caddesi 14 numarada bina çöktü, 3 kişi enkaz altında, yardım edin."
HERE = Location(lat_e5=4098100, lon_e5=2872150)


class FakeWhisper:
    def __init__(self) -> None:
        self.seen: list[int] = []

    def transcribe(self, audio16k: np.ndarray) -> tuple[str, list[Word]]:
        self.seen.append(audio16k.size)
        return TEXT, []


def test_utterance_fields_read_prosody_at_the_phone_rate() -> None:
    wide = utterance_fields(Transcript(TEXT, (), sine(200, 1.0, SAMPLE_RATE)), HERE)
    phone = utterance_fields(
        Transcript(TEXT, (), sine(200, 1.0, PHONE_SAMPLE_RATE)), HERE, PHONE_SAMPLE_RATE
    )
    assert phone.prosody == wide.prosody  # same speech, same pitch and rate at either rate
    assert anlam.decode(anlam.encode(phone)).text == TEXT


async def test_text_channel_takes_8k_phone_audio() -> None:
    whisper = FakeWhisper()
    rate = PHONE_SAMPLE_RATE
    channel = TextChannel(Transcriber(backend=whisper, sample_rate=rate), sample_rate=rate)
    assert await channel.utterance(bytes(2 * rate), HERE) is None  # 1 s of silence
    pcm = (sine(300, 1.0, rate) * 16_000 / 0.5).astype(np.int16).tobytes()
    out = await channel.utterance(pcm, HERE)
    assert out is not None and out.text == TEXT
    assert out.speech_s == pytest.approx(1.0, abs=0.05)
    assert whisper.seen == [pytest.approx(16_000, abs=800)]  # Whisper still gets 16 kHz


def test_text_channel_rate_must_match_its_transcriber() -> None:
    assert TextChannel(sample_rate=PHONE_SAMPLE_RATE).transcriber.sample_rate == PHONE_SAMPLE_RATE
    assert TextChannel().sample_rate == SAMPLE_RATE  # the browser edge is unchanged
    with pytest.raises(ValueError):
        TextChannel(Transcriber(backend=FakeWhisper()), sample_rate=PHONE_SAMPLE_RATE)


def test_resampler_inputs_agree_and_broken_frames_fail_loudly() -> None:
    pcm = (sine(700, 0.1, 8_000) * 20_000).astype(np.int16)
    as_bytes = StreamResampler(8_000, 24_000).process(pcm.tobytes())
    np.testing.assert_array_equal(StreamResampler(8_000, 24_000).process(pcm), as_bytes)
    with pytest.raises(ValueError):  # half a sample: a torn frame must not pass silently
        StreamResampler(8_000, 24_000).process(b"\x00")
    assert ulaw_decode(b"").size == 0 and alaw_encode(b"") == b""
