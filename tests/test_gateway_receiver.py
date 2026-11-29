import asyncio
import itertools
import logging
import time
from typing import Any

import numpy as np
import pytest

from kadem.codecs import anlam
from kadem.codecs.anlam import AnlamFields, Prosody
from kadem.codecs.opus import OpusEncoder
from kadem.edge import relay_client as rc
from kadem.gateway import frames
from kadem.gateway import receiver as receiver_mod
from kadem.gateway.fakephone import FakePhone
from kadem.gateway.leg import FRAME_BYTES
from kadem.gateway.mimi_pool import MimiPool
from kadem.gateway.playout import Playout
from kadem.gateway.receiver import LEAD_FRAMES, Receiver
from kadem.gateway.seal import LegSeal
from kadem.gateway.segmenter import EchoGate

TEXT = "enkaz altında üç kişi var"
PROSODY = Prosody(rate=45, pitch=20, energy=120, emphasis=(False, True, False, False, False))


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class FakeSpeaker:
    def __init__(self, seconds: float = 0.5) -> None:
        self.seconds = seconds
        self.said: list[tuple[str, Prosody | None]] = []

    def speak(self, text: str, prosody: Prosody | None = None) -> bytes:
        self.said.append((text, prosody))
        return np.full(round(self.seconds * 24_000), 3000, dtype="<i2").tobytes()


class FakeModel:
    def reset_streaming(self) -> None:
        pass


class FakeMimiDecoder:
    def decode_frame(self, payload: bytes) -> bytes:
        return np.full(7680, 2000, dtype="<i2").tobytes()  # 320 ms at 24 kHz


def tone_24k(seconds: float, hz: float = 1000.0) -> bytes:
    t = np.arange(round(seconds * 24_000)) / 24_000
    return (np.sin(2 * np.pi * hz * t) * 8000).astype("<i2").tobytes()


def utterance(seq: int, tier: int) -> dict[str, Any]:
    payload = anlam.encode(AnlamFields(prosody=PROSODY, text=TEXT))
    return rc.frame("p-a-b", seq, tier, "utterance", payload, t_send_ms=seq * 60)


def make(phone: FakePhone, clock: Clock, **kw: Any) -> Receiver:
    return Receiver(phone, clock=clock, playout=Playout(comfort_db=None), **kw)


async def play_out(rx: Receiver, clock: Clock, seconds: float) -> None:
    for _ in range(round(seconds / 0.02)):
        clock.t += 0.02
        await rx.tick(clock.t)


async def test_tier1_tone_decodes_to_8k_in_20ms_frames() -> None:
    phone, clock = FakePhone(b""), Clock()
    rx = make(phone, clock)
    for seq, payload in enumerate(OpusEncoder().encode_frames(tone_24k(0.6))):
        await rx.handle(rc.frame("p-a-b", seq, 1, "audio", payload, t_send_ms=seq * 60))
    await rx.drain()
    assert abs(rx.playout.queued_s - 0.6) < 0.02  # 10 x 60 ms, less the decoder delay
    await play_out(rx, clock, 1.0)
    assert len(phone.played) == 50 * FRAME_BYTES
    pcm = np.frombuffer(bytes(phone.played), dtype="<i2").astype(float)
    spectrum = np.abs(np.fft.rfft(pcm))
    assert abs(np.argmax(spectrum) * 8000 / pcm.size - 1000) < 20
    assert rx.reorder.lost == 0 and rx.playout.underruns == 1  # once, at the end of the spurt
    await rx.close()


async def test_lost_tier1_frame_becomes_silence_of_its_length() -> None:
    phone, clock = FakePhone(b""), Clock()
    rx = make(phone, clock)
    frames = OpusEncoder().encode_frames(tone_24k(0.24))
    for seq in (0, 1, 3):  # seq 2 lost on the link
        await rx.handle(rc.frame("p-a-b", seq, 1, "audio", frames[seq], t_send_ms=seq * 60))
    await rx.drain()
    queued = rx.playout.queued_s
    await rx.tick(0.05)  # seq 3 has waited long enough for 2 (40 ms); still prebuffering (60 ms)
    await rx.drain()
    assert rx.reorder.lost == 1
    assert rx.concealed_s == pytest.approx(0.06)
    assert rx.playout.queued_s - queued == pytest.approx(0.12)  # gap + frame 3
    await rx.close()


async def test_tier3_utterance_is_spoken_and_closes_the_echo_gate() -> None:
    phone, clock = FakePhone(b""), Clock()
    gate, speaker = EchoGate(tail_s=0.3), FakeSpeaker(0.5)
    rx = make(phone, clock, gate=gate, speaker=speaker)
    await rx.handle(utterance(0, 3))
    await rx.drain()
    assert speaker.said == [(TEXT, PROSODY)] and rx.spoken == 1
    assert rx.playout.queued_s == pytest.approx(0.5)
    assert gate.is_open(clock.t)
    await play_out(rx, clock, 0.2)  # prebuffer, then speech starts
    assert not gate.is_open(clock.t)
    await play_out(rx, clock, 0.5)  # speech done
    assert not gate.is_open(clock.t)  # tail
    await play_out(rx, clock, 0.3)
    assert gate.is_open(clock.t)
    assert np.count_nonzero(np.frombuffer(bytes(phone.played), "<i2")) == 4000  # 0.5 s at 8 kHz
    await rx.close()


async def test_tier3_speech_waits_until_the_near_side_stops_speaking() -> None:  # #201
    phone, clock = FakePhone(b""), Clock()
    gate, speaker = EchoGate(tail_s=0.3), FakeSpeaker(0.5)
    rx = make(phone, clock, gate=gate, speaker=speaker)
    gate.near_speaking = True  # this phone's caller is inside an utterance
    await rx.handle(utterance(0, 3))
    await rx.drain()
    await play_out(rx, clock, 1.0)
    assert gate.is_open(clock.t)  # the caller is not muted mid-sentence
    assert not np.any(np.frombuffer(bytes(phone.played), "<i2"))
    assert rx.playout.queued_s == pytest.approx(0.5)
    gate.near_speaking = False  # the utterance ended: the far side's sentence is read now
    await play_out(rx, clock, 0.1)
    assert not gate.is_open(clock.t)
    await play_out(rx, clock, 0.8)
    assert np.count_nonzero(np.frombuffer(bytes(phone.played), "<i2")) == 4000
    await rx.close()


async def test_tier1_utterance_is_not_spoken() -> None:
    phone, clock = FakePhone(b""), Clock()
    speaker = FakeSpeaker()
    rx = make(phone, clock, speaker=speaker)
    await rx.handle(utterance(0, 1))
    await rx.drain()
    assert speaker.said == [] and rx.playout.queued_s == 0
    await rx.close()


async def test_tier2_decodes_with_a_pooled_model_and_gives_it_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(receiver_mod, "_mimi_decoder", lambda model: FakeMimiDecoder())
    pool = MimiPool(size=1, load=FakeModel)
    phone, clock, speaker = FakePhone(b""), Clock(), FakeSpeaker()
    rx = make(phone, clock, mimi=pool, speaker=speaker)
    await rx.handle(rc.frame("p-a-b", 0, 2, "audio", b"\x04", t_send_ms=0))
    await rx.handle(utterance(1, 2))
    await rx.drain()
    assert pool.in_use == 1
    assert rx.playout.queued_s == pytest.approx(0.32, abs=0.005)
    assert speaker.said == []  # the audio carried it
    await rx.close()
    assert pool.in_use == 0


class CountingModel:
    def __init__(self) -> None:
        self.resets = 0

    def reset_streaming(self) -> None:
        self.resets += 1


def test_fade_in_ramps_only_the_start() -> None:
    pcm = np.full(1000, 1000, dtype="<i2").tobytes()
    out = np.frombuffer(receiver_mod.fade_in(pcm, 480), dtype="<i2")
    assert out[0] == 0 and 0 < out[240] < 1000 and (out[480:] == 1000).all()
    assert np.all(np.diff(out[:480].astype(int)) >= 0)
    assert len(receiver_mod.fade_in(pcm[:10], 480)) == 10  # shorter than the fade: all of it


async def test_tier_change_fades_in_and_tier2_after_tier1_resets_mimi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The sender takes a fresh Mimi model when it goes 1 -> 2 and keeps its stream through tier 3,
    # so the decoder resets after tier-1 audio only, not after a pause or a stretch of tier 3.
    monkeypatch.setattr(receiver_mod, "_mimi_decoder", lambda model: FakeMimiDecoder())
    model = CountingModel()
    pool = MimiPool(size=1, load=lambda: model)
    phone, clock = FakePhone(b""), Clock()
    rx = make(phone, clock, mimi=pool, speaker=FakeSpeaker())
    opus = OpusEncoder().encode_frames(tone_24k(0.12))
    seq = itertools.count()

    async def audio(tier: int, payload: bytes) -> None:
        n = next(seq)
        await rx.handle(rc.frame("p-a-b", n, tier, "audio", payload, t_send_ms=n * 60))
        await rx.drain()

    await audio(2, b"\x04")  # the first tier-2 audio: a model fresh from the pool
    assert model.resets == 1
    await audio(2, b"\x04")
    await rx.handle(utterance(next(seq), 3))  # tier 3 in between: no audio, the stream goes on
    await audio(2, b"\x04")
    assert model.resets == 1
    for payload in opus:
        await audio(1, payload)
    rx.playout.clear()

    def start() -> float:  # mean level 5-10 ms into the newest chunk (after the 4 ms resampler)
        pcm = np.frombuffer(rx.playout._take(160)[0], dtype="<i2")
        rx.playout.clear()
        return float(np.abs(pcm[40:80].astype(float)).mean())

    await audio(2, b"\x04")
    assert model.resets == 2  # tier 2 again after tier 1: the sender's model is fresh
    assert start() < 1200  # faded in after the tier change (2000 at full level)
    await audio(2, b"\x04")
    assert start() > 1800  # no fade inside a tier
    await rx.close()


async def test_tier2_without_a_free_model_speaks_the_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(receiver_mod, "_mimi_decoder", lambda model: FakeMimiDecoder())
    pool = MimiPool(size=1, load=FakeModel)
    pool.acquire()  # another stream holds the only model
    phone, clock, speaker = FakePhone(b""), Clock(), FakeSpeaker(0.2)
    rx = make(phone, clock, mimi=pool, speaker=speaker)
    await rx.handle(rc.frame("p-a-b", 0, 2, "audio", b"\x04", t_send_ms=0))
    await rx.handle(utterance(1, 2))
    await rx.drain()
    assert speaker.said == [(TEXT, PROSODY)]
    assert rx.playout.queued_s == pytest.approx(0.2)
    await rx.close()
    assert pool.in_use == 1


async def test_bad_frame_does_not_stop_the_leg() -> None:
    phone, clock = FakePhone(b""), Clock()
    speaker = FakeSpeaker(0.1)
    rx = make(phone, clock, speaker=speaker)
    await rx.handle(rc.frame("p-a-b", 0, 3, "utterance", b"\xff\xff", t_send_ms=0))
    await rx.handle(utterance(1, 3))
    await rx.drain()
    assert speaker.said == [(TEXT, PROSODY)]
    await rx.close()


async def test_run_writes_one_frame_every_20ms() -> None:
    # Judge the pace from the tick times, not from a wall-clock window: a busy test machine can
    # stall the event loop past the restart threshold, and run() then skips the missed ticks.
    ticks: list[float] = []

    def clock() -> float:
        ticks.append(time.monotonic())
        return ticks[-1]

    phone = FakePhone(b"")
    rx = Receiver(phone, clock=clock)
    task = asyncio.create_task(rx.run())
    async with asyncio.timeout(3.0):  # 15 ticks take 0.3 s
        while len(ticks) < LEAD_FRAMES + 15:
            await asyncio.sleep(0.005)
    await rx.close()
    await task
    frames = len(phone.played) // FRAME_BYTES
    assert len(phone.played) % FRAME_BYTES == 0
    assert frames == len(ticks)  # one frame per tick
    steady = ticks[LEAD_FRAMES:]
    gaps = sorted(b - a for a, b in itertools.pairwise(steady))
    assert 0.015 <= gaps[len(gaps) // 2] <= 0.03  # 20 ms apart
    assert len(steady) <= (steady[-1] - steady[0]) / 0.02 + 2  # never a burst


async def test_close_during_a_slow_mimi_load_gives_the_model_back() -> None:
    def slow_load() -> FakeModel:
        time.sleep(0.2)
        return FakeModel()

    pool = MimiPool(size=1, load=slow_load)
    rx = Receiver(FakePhone(b""), mimi=pool)
    await rx.handle(rc.frame("p-a-b", 0, 2, "audio", b"\0" * 10, t_send_ms=0))
    await asyncio.sleep(0.05)  # the worker is inside acquire
    await rx.close()
    assert pool.in_use == 0
    assert pool.acquire() is not None


async def test_binary_frames_play_like_json_ones() -> None:
    """The same tier-1 frames, one lost, as JSON and as binary (contract 4.3): same playout."""
    payloads = OpusEncoder().encode_frames(tone_24k(0.6))
    t0 = rc.epoch_ms()
    results = []
    for binary in (False, True):
        phone, clock = FakePhone(b""), Clock()
        rx = make(phone, clock)
        for seq, payload in enumerate(payloads, 1):
            if seq == 5:
                continue  # lost on the link
            t_ms = t0 + seq * 60
            if binary:
                await rx.handle_binary(frames.encode(3, seq, 1, "audio", t_ms, payload))
            else:
                await rx.handle(rc.frame("p-a-b", seq, 1, "audio", payload, t_send_ms=t_ms))
        await play_out(rx, clock, 1.0)  # past the reorder wait for the missing frame
        await rx.drain()
        results.append((rx.frames_in, rx.concealed_s, phone.played))
    assert results[0] == results[1]
    assert results[0][1] == pytest.approx(0.06)  # the lost frame became 60 ms of silence


async def test_binary_seq_wraps_without_a_gap() -> None:
    phone, clock = FakePhone(b""), Clock()
    rx = make(phone, clock)
    t0 = rc.epoch_ms()
    payloads = OpusEncoder().encode_frames(tone_24k(0.24))
    for i, payload in enumerate(payloads):
        seq = 65534 + i  # 65534, 65535, then 0 and 1 on the wire
        await rx.handle_binary(frames.encode(3, seq, 1, "audio", t0 + i * 60, payload))
    await rx.handle_binary(b"\x01\x02")  # a bad frame is skipped
    await rx.drain()
    assert rx.frames_in == len(payloads) == 4
    assert rx.concealed_s == 0


async def test_binary_after_json_past_65535_plays_like_json() -> None:
    """JSON and binary frames may mix (4.3): the binary seq is restored from the JSON one."""
    t0 = rc.epoch_ms()
    payloads = OpusEncoder().encode_frames(tone_24k(0.18))
    results = []
    for binary in (False, True):
        phone, clock = FakePhone(b""), Clock()
        rx = make(phone, clock)
        await rx.handle(rc.frame("p-a-b", 70000, 1, "audio", payloads[0], t_send_ms=t0))
        for i, payload in enumerate(payloads[1:], 1):
            seq, t_ms = 70000 + i, t0 + i * 60
            if binary:
                await rx.handle_binary(frames.encode(3, seq, 1, "audio", t_ms, payload))
            else:
                await rx.handle(rc.frame("p-a-b", seq, 1, "audio", payload, t_send_ms=t_ms))
        await play_out(rx, clock, 1.0)
        await rx.drain()
        results.append((rx.reorder.late, rx.concealed_s, phone.played))
    assert results[0] == results[1]
    assert results[1][0] == 0  # no binary frame taken as late


# --- seal (contract 8.4, G11 #113) ---------------------------------------------------------------

MASTER = bytes(range(32))
CALL = "a-153402-7f3c9a1e-a-b"  # pair ids carry a random suffix (#117)


async def test_sealed_frames_play_like_plain_ones_and_bad_ones_are_dropped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Same tier-1 frames plain and sealed: same playout. A tampered frame, one moved to another
    tier and one sealed for the other direction do not open and play as lost frames."""
    payloads = OpusEncoder().encode_frames(tone_24k(0.6))
    sealer, other_dir = LegSeal(MASTER, CALL), LegSeal(MASTER, "a-153402-7f3c9a1e-b-a")
    t0 = rc.epoch_ms()
    results = []
    for key in (None, MASTER):
        phone, clock = FakePhone(b""), Clock()
        rx = make(phone, clock, call_id=CALL, seal_key=key)
        for seq, payload in enumerate(payloads, 1):
            if key is not None:
                payload = sealer.seal(seq, payload, tier=1, kind="audio")
            await rx.handle_binary(frames.encode(3, seq, 1, "audio", t0 + seq * 60, payload))
        await play_out(rx, clock, 1.0)
        await rx.drain()
        results.append((rx.frames_in, rx.concealed_s, phone.played))
    assert results[0] == results[1] and rx.unopened == 0

    phone, clock = FakePhone(b""), Clock()
    rx = make(phone, clock, call_id=CALL, seal_key=MASTER)
    sealer = LegSeal(MASTER, CALL)  # a new sender leg: seqs start again under the same key
    with caplog.at_level(logging.WARNING, logger=receiver_mod.__name__):
        for seq, payload in enumerate(payloads, 1):
            sealed = sealer.seal(seq, payload, tier=1, kind="audio")
            tier = 1
            if seq == 2:
                sealed = bytes([sealed[0] ^ 1]) + sealed[1:]  # tampered on the link
            elif seq == 3:
                tier = 2  # moved to another tier
            elif seq == 4:
                sealed = other_dir.seal(seq, payload, tier=1, kind="audio")
            await rx.handle(rc.frame(CALL, seq, tier, "audio", sealed, t_send_ms=t0 + seq * 60))
    await play_out(rx, clock, 1.0)
    await rx.drain()
    assert (rx.frames_in, rx.unopened) == (len(payloads) - 3, 3)
    assert len(caplog.records) == 1  # one warning, not one per frame
    assert rx.concealed_s == pytest.approx(0.18)  # three 60 ms frames became silence


async def test_sealed_binary_frames_open_across_the_u16_seq_wrap() -> None:
    """The nonce takes the full seq, so frames past 65535 open only if the u16 seq is restored."""
    payloads = OpusEncoder().encode_frames(tone_24k(0.6))
    sealer, t0 = LegSeal(MASTER, CALL), rc.epoch_ms()
    rx = make(FakePhone(b""), Clock(), call_id=CALL, seal_key=MASTER)
    for seq, payload in enumerate(payloads, 65_533):  # 65533 .. past 65536
        sealed = sealer.seal(seq, payload, tier=1, kind="audio")
        await rx.handle_binary(frames.encode(3, seq, 1, "audio", t0 + seq * 60, sealed))
    assert (rx.frames_in, rx.unopened) == (len(payloads), 0)
    await rx.close()


async def test_forged_binary_frames_do_not_move_the_seq_reference() -> None:
    """Frames that do not open must not shift the u16 seq restore, or every real frame after them
    would get the wrong nonce and be dropped too."""
    payloads = OpusEncoder().encode_frames(tone_24k(0.6))
    sealer, t0 = LegSeal(MASTER, CALL), rc.epoch_ms()
    rx = make(FakePhone(b""), Clock(), call_id=CALL, seal_key=MASTER)
    for seq, payload in enumerate(payloads, 1):
        if seq == 3:  # two forged frames that would walk the reference to 60000 if they counted
            for forged in (32_000, 60_000):
                await rx.handle_binary(frames.encode(3, forged, 1, "audio", t0, bytes(40)))
        sealed = sealer.seal(seq, payload, tier=1, kind="audio")
        await rx.handle_binary(frames.encode(3, seq, 1, "audio", t0 + seq * 60, sealed))
    assert (rx.frames_in, rx.unopened) == (len(payloads), 2)
    await rx.close()


async def test_close_logs_the_drop_counters_once_in_seconds(
    caplog: pytest.LogCaptureFixture,
) -> None:
    phone, clock = FakePhone(b""), Clock()
    rx = Receiver(phone, clock=clock, playout=Playout(comfort_db=None, max_audio_s=0.1))
    frames = OpusEncoder().encode_frames(tone_24k(0.24))
    for seq in (0, 1, 3):  # seq 2 lost on the link
        await rx.handle(rc.frame("p-a-b", seq, 1, "audio", frames[seq], t_send_ms=seq * 60))
    await rx.drain()
    await rx.tick(0.05)  # seq 2 given up (60 ms concealed); over 100 ms queued, oldest dropped
    await rx.drain()
    dropped_s = rx.playout.dropped_bytes / 2 / 8000
    assert 0.05 < dropped_s < 0.25 and rx.reorder.lost == 1
    await play_out(rx, clock, 0.5)  # plays the rest and runs dry once
    with caplog.at_level(logging.INFO, logger=receiver_mod.__name__):
        await rx.close()
        await rx.close()
    lines = [r.getMessage() for r in caplog.records if "played:" in r.getMessage()]
    assert lines == [
        f"[{rx.call_id}] played: 3 frames in, 1 lost, 0 late, 1 underruns, "
        f"{dropped_s:.2f} s audio dropped, 0.06 s concealed"
    ]
