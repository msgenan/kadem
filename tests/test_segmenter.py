import numpy as np
import pytest

from kadem.codecs.audio import to_int16
from kadem.gateway.segmenter import EchoGate, Segmenter, Utterance

RATES = [8_000, 24_000]
FRAME_S = 0.02


def silence(sr: int, seconds: float) -> np.ndarray:
    return np.zeros(round(sr * seconds), dtype=np.float32)


def noise(sr: int, seconds: float, db: float, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return (rng.standard_normal(round(sr * seconds)) * 10 ** (db / 20)).astype(np.float32)


def tone(sr: int, seconds: float, amp: float = 0.3, hz: float = 440.0) -> np.ndarray:
    t = np.arange(round(sr * seconds)) / sr
    return (amp * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def cat(*parts: np.ndarray) -> np.ndarray:
    return np.concatenate(parts)


def run(seg: Segmenter, audio: np.ndarray, chunk: int | None = None) -> list[Utterance]:
    chunk = chunk or seg.sample_rate // 50
    out: list[Utterance] = []
    for i in range(0, audio.size, chunk):
        out += seg.push(audio[i : i + chunk])
    last = seg.flush()
    return [*out, *([last] if last else [])]


@pytest.mark.parametrize("sr", RATES)
def test_silence_and_line_noise_give_nothing(sr: int) -> None:
    seg = Segmenter(sr)
    assert run(seg, cat(silence(sr, 2), noise(sr, 3, db=-60))) == []
    assert not seg.speaking


@pytest.mark.parametrize("sr", RATES)
def test_one_utterance_with_pre_roll_and_hangover(sr: int) -> None:
    seg = Segmenter(sr)
    audio = cat(silence(sr, 1), tone(sr, 1.5), silence(sr, 2))
    out: list[Utterance] = []
    for i in range(0, audio.size, sr // 50):
        out += seg.push(audio[i : i + sr // 50])
        t = (i + sr // 50) / sr
        if 1.2 < t < 2.5:
            assert seg.speaking
    assert seg.flush() is None and not seg.speaking
    assert len(out) == 1
    u = out[0]
    assert not u.cut
    assert u.start_s == pytest.approx(0.85, abs=FRAME_S)  # 0.15 s pre-roll
    assert u.end_s == pytest.approx(2.65, abs=FRAME_S)  # 0.15 s tail
    assert u.voiced_s == pytest.approx(1.5, abs=FRAME_S)
    assert u.audio.dtype == np.float32
    assert u.audio.size == round((u.end_s - u.start_s) * sr)
    np.testing.assert_array_equal(u.audio, audio[round(u.start_s * sr) : round(u.end_s * sr)])


@pytest.mark.parametrize("sr", RATES)
def test_short_pause_is_kept_long_pause_splits(sr: int) -> None:
    word = tone(sr, 0.6)
    kept = run(Segmenter(sr), cat(silence(sr, 0.5), word, silence(sr, 0.3), word, silence(sr, 1)))
    assert len(kept) == 1
    assert kept[0].voiced_s == pytest.approx(1.2, abs=FRAME_S)
    split = run(Segmenter(sr), cat(silence(sr, 0.5), word, silence(sr, 0.8), word, silence(sr, 1)))
    assert len(split) == 2
    assert split[0].end_s <= split[1].start_s


@pytest.mark.parametrize("sr", RATES)
def test_result_does_not_depend_on_chunking_or_input_type(sr: int) -> None:
    rng = np.random.default_rng(1)
    parts = [noise(sr, 0.4, db=-60)]
    for _ in range(6):
        parts += [tone(sr, rng.uniform(0.1, 1.5), amp=rng.uniform(0.05, 0.5))]
        parts += [noise(sr, rng.uniform(0.1, 1.2), db=-60, seed=int(rng.integers(1000)))]
    audio = to_int16(cat(*parts))
    want = run(Segmenter(sr), audio.astype(np.float32) / 32768.0)
    assert len(want) >= 2
    for chunk in (1, 7, sr // 50, 333, sr // 5, audio.size):
        got = run(Segmenter(sr), audio, chunk)  # int16 array input
        assert [(u.start_s, u.end_s, u.voiced_s, u.cut) for u in got] == [
            (u.start_s, u.end_s, u.voiced_s, u.cut) for u in want
        ]
        for g, w in zip(got, want, strict=True):
            np.testing.assert_array_equal(g.audio, w.audio)
    as_bytes = Segmenter(sr)
    got_bytes = [
        u for i in range(0, audio.size, 333) for u in as_bytes.push(audio[i : i + 333].tobytes())
    ]
    assert [u.start_s for u in got_bytes] == [u.start_s for u in want[: len(got_bytes)]]


@pytest.mark.parametrize("sr", RATES)
def test_clicks_under_min_speech_are_dropped(sr: int) -> None:
    clicks = cat(*[cat(tone(sr, 0.1, amp=0.8), silence(sr, 1)) for _ in range(5)])
    assert run(Segmenter(sr), clicks) == []
    seg = Segmenter(sr)
    seg.push(cat(silence(sr, 0.2), tone(sr, 0.04, amp=0.8)))  # shorter than the onset
    assert not seg.speaking


@pytest.mark.parametrize("sr", RATES)
def test_max_length_cut_lands_on_a_pause(sr: int) -> None:
    seg = Segmenter(sr, max_s=3.0, cut_search_s=1.0)
    # speech from 0.5 s to 4.9 s with a 0.1 s dip at 2.8 s (shorter than the hangover)
    audio = cat(silence(sr, 0.5), tone(sr, 2.3), silence(sr, 0.1), tone(sr, 2.0), silence(sr, 1))
    out = run(seg, audio)
    assert len(out) == 2
    first, second = out
    assert first.cut and not second.cut
    assert first.start_s == pytest.approx(0.35, abs=FRAME_S)
    assert 2.8 <= first.end_s <= 2.9 + FRAME_S
    assert second.start_s == pytest.approx(first.end_s)
    assert second.end_s == pytest.approx(5.05, abs=FRAME_S)
    assert first.voiced_s + second.voiced_s == pytest.approx(4.3, abs=2 * FRAME_S)


@pytest.mark.parametrize("sr", RATES)
def test_long_speech_is_cut_into_pieces_under_the_maximum(sr: int) -> None:
    # issue #57: a 65 s monologue must still become text packets
    word, gap = tone(sr, 0.4), silence(sr, 0.16)
    audio = cat(silence(sr, 0.5), *[cat(word, gap) for _ in range(118)], silence(sr, 1))
    out = run(Segmenter(sr), audio)
    assert len(out) >= 4
    assert all(u.end_s - u.start_s <= 20.0 + 1e-9 for u in out)
    assert [u.cut for u in out] == [True] * (len(out) - 1) + [False]
    assert sum(u.voiced_s for u in out) == pytest.approx(118 * 0.4, abs=0.5)


@pytest.mark.parametrize("sr", RATES)
def test_noise_floor_adapts_to_a_noisy_line(sr: int) -> None:
    seg = Segmenter(sr)
    loud_noise = noise(sr, 8, db=-38)  # above the absolute threshold, so the floor must learn it
    run_until = run(seg, loud_noise)
    assert all(u.start_s < 3 for u in run_until)  # at most a start-up blip, then quiet
    seg = Segmenter(sr)
    out = run(
        seg, cat(loud_noise, tone(sr, 1.0, amp=0.2) + noise(sr, 1.0, db=-38, seed=5), loud_noise)
    )
    speech = [u for u in out if u.start_s > 7]
    assert len(speech) == 1
    assert speech[0].start_s == pytest.approx(7.85, abs=FRAME_S)


@pytest.mark.parametrize("sr", RATES)
def test_flush_closes_open_speech(sr: int) -> None:
    seg = Segmenter(sr)
    assert seg.push(cat(silence(sr, 0.5), tone(sr, 1.0))) == []
    assert seg.speaking
    u = seg.flush()
    assert u is not None and not u.cut
    assert u.end_s == pytest.approx(1.5, abs=FRAME_S)
    assert not seg.speaking and seg.flush() is None


def test_rate_without_whole_frame_is_rejected() -> None:
    with pytest.raises(ValueError):
        Segmenter(11_025)


def test_echo_gate_mutes_while_playing_and_for_the_tail() -> None:
    gate = EchoGate(tail_s=0.3)
    assert gate.is_open(0.0)
    gate.played(1.0, 0.5)
    assert not gate.is_open(1.0)
    assert not gate.is_open(1.49)
    assert not gate.is_open(1.79)  # tail
    assert gate.is_open(1.8)


def test_echo_gate_queues_playback_and_follows_paced_frames() -> None:
    gate = EchoGate(tail_s=0.3)
    gate.played(1.0, 0.5)
    gate.played(1.1, 0.5)  # queued behind the first clip
    assert not gate.is_open(2.29)
    assert gate.is_open(2.3)
    paced = EchoGate(tail_s=0.3)
    for i in range(50):  # 1 s of 20 ms frames handed over in real time
        paced.played(10 + i * FRAME_S, FRAME_S)
    assert not paced.is_open(11.29)
    assert paced.is_open(11.3)


@pytest.mark.parametrize("sr", RATES)
def test_muted_audio_counts_as_silence_and_is_stored_as_zeros(sr: int) -> None:
    seg = Segmenter(sr)
    assert seg.push(cat(silence(sr, 0.5), tone(sr, 2.0)), muted=True) == []
    assert not seg.speaking
    seg.push(cat(silence(sr, 0.5), tone(sr, 1.0)))
    out = seg.push(tone(sr, 0.6), muted=True)  # the gate shuts mid-speech: the utterance ends
    assert len(out) == 1
    assert out[0].end_s == pytest.approx(4.15, abs=FRAME_S)
    assert not out[0].audio[-round(0.15 * sr) :].any()


@pytest.mark.parametrize("sr", RATES)
def test_echo_of_played_audio_is_not_captured(sr: int) -> None:
    gate, seg, win = EchoGate(), Segmenter(sr), sr // 50
    # the far side's TTS plays 0.5-2.0 s and echoes back into capture; the caller speaks 3.0-4.0 s
    capture = cat(
        silence(sr, 0.5), tone(sr, 1.5, amp=0.2), silence(sr, 1.0), tone(sr, 1.0), silence(sr, 1)
    )
    out: list[Utterance] = []
    for i in range(0, capture.size, win):
        now = i / sr
        if 0.5 <= now < 2.0:
            gate.played(now, FRAME_S)
        out += seg.push(capture[i : i + win], muted=not gate.is_open(now))
    assert len(out) == 1
    assert out[0].start_s == pytest.approx(2.85, abs=FRAME_S)


@pytest.mark.parametrize("sr", RATES)
def test_empty_pushes_change_nothing(sr: int) -> None:
    seg = Segmenter(sr)
    assert seg.push(b"") == [] and seg.push(np.zeros(0, dtype=np.int16)) == []
    assert seg.flush() is None
    audio = cat(silence(sr, 0.5), tone(sr, 1.0), silence(sr, 1))
    want = run(Segmenter(sr), audio)
    got: list[Utterance] = []
    for i in range(0, audio.size, 333):
        got += seg.push(audio[i : i + 333]) + seg.push(b"")
    last = seg.flush()
    got += [last] if last else []
    assert [(u.start_s, u.end_s) for u in got] == [(u.start_s, u.end_s) for u in want]


def feed(seg: Segmenter, audio: np.ndarray) -> list[Utterance]:
    """Push in 20 ms frames without closing the stream (unlike `run`)."""
    step = seg.sample_rate // 50
    return [u for i in range(0, audio.size, step) for u in seg.push(audio[i : i + step])]


def test_split_cuts_at_the_quietest_recent_frame_and_speech_goes_on() -> None:
    sr = 8_000
    seg = Segmenter(sr)
    assert seg.split() is None and not seg.pause  # nothing open
    feed(seg, cat(tone(sr, 1.0), tone(sr, 0.06, amp=0.05), tone(sr, 0.1)))
    assert seg.speaking and not seg.pause
    head = seg.split(lookback_s=0.3)
    assert head is not None and head.cut and seg.speaking
    assert 1.0 < head.end_s <= 1.06  # inside the quiet dip at 1.00-1.06 s, not at the end
    tail = feed(seg, cat(tone(sr, 0.5), silence(sr, 1.0)))
    assert len(tail) == 1 and tail[0].start_s == pytest.approx(head.end_s)  # no gap, no overlap


def test_split_keeps_a_head_too_short_to_transcribe() -> None:
    sr = 8_000
    seg = Segmenter(sr)
    feed(seg, tone(sr, 0.15))
    assert seg.speaking and seg.split() is None  # under MIN_SPEECH_S: not cut off
    out = feed(seg, cat(tone(sr, 1.0), silence(sr, 1.0)))
    assert len(out) == 1 and out[0].voiced_s >= 1.1  # still one utterance with the head


def test_pause_is_an_unvoiced_frame_inside_an_utterance() -> None:
    sr = 8_000
    seg = Segmenter(sr)
    feed(seg, tone(sr, 0.5))
    assert not seg.pause
    feed(seg, silence(sr, 0.04))
    assert seg.pause and seg.speaking
