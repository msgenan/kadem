import asyncio
import itertools
import time
from typing import Any

import numpy as np
import pytest

from kadem.codecs import anlam
from kadem.codecs.anlam import AnlamFields, Prosody
from kadem.codecs.opus import OpusEncoder
from kadem.edge import relay_client as rc
from kadem.gateway import receiver as receiver_mod
from kadem.gateway.fakephone import FakePhone
from kadem.gateway.leg import FRAME_BYTES
from kadem.gateway.mimi_pool import MimiPool
from kadem.gateway.playout import Playout
from kadem.gateway.receiver import LEAD_FRAMES, Receiver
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
    await rx.tick(0.08)  # seq 3 has waited long enough for 2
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
