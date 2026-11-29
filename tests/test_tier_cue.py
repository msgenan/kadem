from typing import Any

import numpy as np
import pytest
from test_gateway_receiver import (
    Clock,
    FakeMimiDecoder,
    FakeModel,
    FakeSpeaker,
    make,
    play_out,
    tone_24k,
    utterance,
)

from kadem.edge import relay_client as rc
from kadem.gateway import cue
from kadem.gateway import receiver as receiver_mod
from kadem.gateway.cue import TierCue, tone
from kadem.gateway.fakephone import FakePhone
from kadem.gateway.leg import FRAME_BYTES, SAMPLE_RATE
from kadem.gateway.mimi_pool import MimiPool
from kadem.gateway.playout import Playout
from kadem.gateway.segmenter import EchoGate

CUE_FRAMES = round(cue.TONE_S / 0.02)  # 6


def samples(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, "<i2").astype(np.float64)


def peak_hz(x: np.ndarray) -> float:
    spectrum = np.abs(np.fft.rfft(x * np.hanning(x.size), n=8192))
    return float(np.argmax(spectrum) * SAMPLE_RATE / 8192)


# --- the tones ---------------------------------------------------------------------------


@pytest.mark.parametrize("way", ["down", "up"])
def test_tone_is_short_soft_and_8k(way: str) -> None:
    pcm = tone(way)
    assert len(pcm) == round(cue.TONE_S * SAMPLE_RATE) * 2  # 120 ms at 8 kHz
    x = samples(pcm)
    voiced = x[np.abs(x) > 0]
    rms_db = 20 * np.log10(np.sqrt(np.mean(x**2)) / 32768)
    assert -30.0 < rms_db < -23.0  # -24 dBFS in the beeps, the gap included here
    assert np.abs(x).max() < 32768 * 10 ** (-20 / 20)
    assert abs(x[0]) < 50 and abs(x[-1]) < 50  # ramped edges, no click
    assert voiced.size > 0


def test_down_is_two_falling_beeps() -> None:
    x = samples(tone("down"))
    beep = round(cue.DOWN_BEEP_S * SAMPLE_RATE)
    gap = x[beep : x.size - beep]
    assert np.all(gap == 0)  # two beeps with silence between
    first, second = peak_hz(x[:beep]), peak_hz(x[-beep:])
    assert abs(first - 880) < 30 and abs(second - 660) < 30


def test_up_is_one_rising_sweep() -> None:
    x = samples(tone("up"))
    third = x.size // 3
    assert np.count_nonzero(x) > 0.95 * x.size  # one beep, no gap
    assert peak_hz(x[:third]) < peak_hz(x[-third:])


def test_unknown_direction_raises() -> None:
    with pytest.raises(ValueError):
        tone("sideways")


def test_enabled_only_with_1() -> None:
    assert cue.enabled({"KADEM_TIER_CUE": "1"})
    assert not cue.enabled({})
    assert not cue.enabled({"KADEM_TIER_CUE": "0"})
    assert not cue.enabled({"KADEM_TIER_CUE": ""})


# --- following the tier ------------------------------------------------------------------


def test_first_frame_sets_the_tier_without_a_tone() -> None:
    tc = TierCue()
    assert tc.frame("audio", 1, 0.0) is None
    assert tc.frame("audio", 1, 0.06) is None
    assert tc.tier == 1


def test_steps_down_and_up() -> None:
    tc = TierCue()
    tc.frame("audio", 1, 0.0)
    assert tc.frame("audio", 2, 1.0) == "down"
    assert tc.frame("utterance", 3, 5.0) == "down"
    assert tc.frame("audio", 2, 10.0) == "up"
    assert tc.frame("audio", 1, 20.0) == "up"


def test_tier1_and_2_utterances_and_intro_do_not_count() -> None:
    tc = TierCue()
    tc.frame("audio", 2, 0.0)
    assert tc.frame("utterance", 1, 5.0) is None  # tier of its audio, which came long ago
    assert tc.frame("utterance", 2, 6.0) is None
    assert tc.frame("intro", 3, 7.0) is None
    assert tc.tier == 2


def test_late_tier3_utterance_after_a_step_up_is_not_a_step_down() -> None:
    tc = TierCue()
    tc.frame("utterance", 3, 0.0)
    assert tc.frame("audio", 2, 10.0) == "up"
    assert tc.frame("utterance", 3, 11.5) is None  # the read part of the step up, after Whisper
    assert tc.tier == 2
    assert tc.frame("utterance", 3, 10.0 + cue.STALE_S + 0.1) == "down"


def test_a_swinging_link_gives_one_tone_per_direction_per_3_s() -> None:
    tc = TierCue()
    tc.frame("audio", 1, 0.0)
    got = [tc.frame("audio", 2 if i % 2 == 0 else 1, 1.0 + 0.5 * i) for i in range(8)]
    assert got == ["down", "up", None, None, None, None, "down", "up"]  # at 1.0/1.5 then 4.0/4.5
    assert tc.tier == 1  # still followed


# --- playing the cue ---------------------------------------------------------------------


def test_cue_mixes_over_comfort_noise_and_counts_for_the_echo_gate() -> None:
    p = Playout(comfort_db=None)
    p.cue(tone("up"))
    out = [p.pull(0.02 * i) for i in range(CUE_FRAMES + 1)]
    assert b"".join(pcm for pcm, _ in out[:CUE_FRAMES]) == tone("up")
    assert [flag for _, flag in out] == [True] * CUE_FRAMES + [False]
    assert out[-1][0] == bytes(FRAME_BYTES)


def test_a_cue_without_echo_does_not_count_for_the_echo_gate() -> None:
    p = Playout(comfort_db=None, prebuffer_s=0.0)
    p.cue(tone("down"), echo=False)
    out = [p.pull(0.02 * i) for i in range(CUE_FRAMES)]
    assert b"".join(pcm for pcm, _ in out) == tone("down")
    assert [flag for _, flag in out] == [False] * CUE_FRAMES
    p.add(bytes(FRAME_BYTES), 1.0, speech=True)  # TTS under no cue still counts
    assert p.pull(1.0) == (bytes(FRAME_BYTES), True)


def test_cue_is_mixed_over_audio_without_delaying_it() -> None:
    p = Playout(comfort_db=None, prebuffer_s=0.0)
    audio = np.full(round(0.2 * SAMPLE_RATE), 1000, dtype="<i2").tobytes()
    p.add(audio, 0.0)
    p.cue(tone("down"))
    out = b"".join(p.pull(0.02 * i)[0] for i in range(10))
    expected = samples(audio) + samples(tone("down") + bytes(len(audio) - len(tone("down"))))
    assert np.array_equal(samples(out), expected)


def test_cue_over_loud_audio_is_clipped_not_wrapped() -> None:
    p = Playout(comfort_db=None, prebuffer_s=0.0)
    loud = np.array([32000, -32000] * round(0.1 * SAMPLE_RATE), dtype="<i2").tobytes()
    p.add(loud, 0.0)
    p.cue(tone("down"))
    out = samples(b"".join(p.pull(0.02 * i)[0] for i in range(CUE_FRAMES)))
    expected = np.clip(samples(loud[: out.size * 2]) + samples(tone("down")), -32768, 32767)
    assert np.array_equal(out, expected)  # saturates at full scale, never wraps around


def test_cue_waits_for_tts_that_is_playing_and_does_not_cut_it() -> None:
    p = Playout(comfort_db=None, prebuffer_s=0.0)
    speech = np.full(round(0.1 * SAMPLE_RATE), 3000, dtype="<i2").tobytes()  # 5 frames
    p.add(speech, 0.0, speech=True)
    assert p.pull(0.0) == (speech[:FRAME_BYTES], True)  # TTS started
    p.cue(tone("down"))
    rest = b"".join(p.pull(0.02 * i)[0] for i in range(1, 5))
    assert rest == speech[FRAME_BYTES:]  # untouched
    cued = b"".join(p.pull(0.02 * i)[0] for i in range(5, 5 + CUE_FRAMES))
    assert cued == tone("down")


def test_tts_does_not_start_under_a_cue() -> None:
    p = Playout(comfort_db=None, prebuffer_s=0.0)
    p.cue(tone("down"))
    assert p.pull(0.0)[0] == tone("down")[:FRAME_BYTES]
    speech = np.full(round(0.1 * SAMPLE_RATE), 3000, dtype="<i2").tobytes()
    p.add(speech, 0.0, speech=True)
    cued = b"".join(p.pull(0.02 * i)[0] for i in range(1, CUE_FRAMES))
    assert cued == tone("down")[FRAME_BYTES:]
    after = b"".join(p.pull(0.02 * i)[0] for i in range(CUE_FRAMES, CUE_FRAMES + 5))
    assert after == speech  # whole, right after the cue


def test_cue_waits_while_the_near_side_speaks() -> None:
    p = Playout(comfort_db=None)
    p.cue(tone("up"))
    assert p.pull(0.0, hold_speech=True) == (bytes(FRAME_BYTES), False)
    assert p.pull(0.02, hold_speech=True) == (bytes(FRAME_BYTES), False)
    assert p.pull(0.04) == (tone("up")[:FRAME_BYTES], True)
    rest = b"".join(p.pull(0.06 + 0.02 * i, hold_speech=True)[0] for i in range(CUE_FRAMES - 1))
    assert rest == tone("up")[FRAME_BYTES:]  # a started cue finishes


def test_cue_is_not_dropped_by_the_bound_or_the_quiet_skip() -> None:
    p = Playout(comfort_db=None, prebuffer_s=0.0)
    p.cue(tone("down"))
    loud = np.full(round(2.0 * SAMPLE_RATE), 1000, dtype="<i2").tobytes()
    p.add(loud, 0.0)  # past max_audio_s: the oldest audio is dropped
    p.add(bytes(round(1.0 * SAMPLE_RATE) * 2), 0.0, steady=True)  # quiet frames, skipped
    assert p.dropped_bytes > 0 and p.skipped_bytes > 0
    out = b"".join(p.pull(0.02 * i)[0] for i in range(CUE_FRAMES))
    assert np.array_equal(samples(out), samples(tone("down")) + 1000)


def test_a_newer_cue_replaces_one_not_started() -> None:
    p = Playout(comfort_db=None)
    p.cue(tone("down"))
    p.cue(tone("up"))
    out = b"".join(p.pull(0.02 * i)[0] for i in range(CUE_FRAMES + 1))
    assert out == tone("up") + bytes(FRAME_BYTES)


def test_clear_drops_cues() -> None:
    p = Playout(comfort_db=None)
    p.cue(tone("down"))
    p.clear()
    assert p.pull(0.0) == (bytes(FRAME_BYTES), False)


# --- in the receiver ---------------------------------------------------------------------


def _tier_frames() -> list[dict[str, Any]]:
    from kadem.codecs.opus import OpusEncoder

    out = [
        rc.frame("p-a-b", seq, 1, "audio", payload, t_send_ms=seq * 60)
        for seq, payload in enumerate(OpusEncoder().encode_frames(tone_24k(0.3)))
    ]
    out.append(rc.frame("p-a-b", len(out), 2, "audio", b"mimi", t_send_ms=len(out) * 60))
    return out


async def _run(monkeypatch: pytest.MonkeyPatch, **kw: Any) -> tuple[FakePhone, Any]:
    monkeypatch.setattr(receiver_mod, "_mimi_decoder", lambda model: FakeMimiDecoder())
    phone, clock = FakePhone(b""), Clock()
    rx = make(phone, clock, mimi=MimiPool(size=1, load=FakeModel), **kw)
    for msg in _tier_frames():
        await rx.handle(msg)
    await rx.drain()
    await play_out(rx, clock, 1.0)
    await rx.close()
    return phone, rx


async def test_receiver_without_the_env_plays_no_cue(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(cue.ENV, raising=False)
    off, rx = await _run(monkeypatch)
    assert rx.cues == 0
    monkeypatch.setenv(cue.ENV, "0")
    zero, _ = await _run(monkeypatch)
    explicit, _ = await _run(monkeypatch, tier_cue=False)
    assert bytes(off.played) == bytes(zero.played) == bytes(explicit.played)


async def test_receiver_with_the_env_cues_a_step_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(cue.ENV, "1")
    on, rx = await _run(monkeypatch)
    assert rx.cues == 1
    off, _ = await _run(monkeypatch, tier_cue=False)
    diff = samples(bytes(on.played)) - samples(bytes(off.played))
    nz = np.flatnonzero(diff)
    assert nz.size > 0 and (nz[-1] - nz[0]) < round(cue.TONE_S * SAMPLE_RATE)


async def test_receiver_cue_closes_the_echo_gate() -> None:
    phone, clock = FakePhone(b""), Clock()
    gate = EchoGate()
    rx = make(phone, clock, gate=gate, speaker=FakeSpeaker(0.2), tier_cue=True)
    await rx.handle(rc.frame("p-a-b", 0, 2, "audio", b"", t_send_ms=0))  # tier 2, no Mimi: empty
    await rx.handle(utterance(1, 3))
    await rx.drain()
    assert rx.cues == 1
    clock.t += 0.02
    await rx.tick(clock.t)
    assert not gate.is_open(clock.t)
    await play_out(rx, clock, 2.0)
    assert rx.spoken == 1
    await rx.close()


async def test_receiver_tier1_to_2_cue_leaves_the_echo_gate_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the tier 3 cue goes with TTS; a tier 1/2 cue must not mute the caller's next words."""
    monkeypatch.setattr(receiver_mod, "_mimi_decoder", lambda model: FakeMimiDecoder())
    phone, clock = FakePhone(b""), Clock()
    gate = EchoGate()
    rx = make(phone, clock, gate=gate, mimi=MimiPool(size=1, load=FakeModel), tier_cue=True)
    for msg in _tier_frames():
        await rx.handle(msg)
    await rx.drain()
    assert rx.cues == 1
    for _ in range(50):
        clock.t += 0.02
        await rx.tick(clock.t)
        assert gate.is_open(clock.t)
    await rx.close()
