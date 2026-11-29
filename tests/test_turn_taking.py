"""#201 on one phone: the far side's tier-3 TTS and the caller's next sentence, one echo gate.

A 20 ms clock drives the real `Receiver` (TTS into the phone) and a `Segmenter` fed the way
`SenderLeg.push` feeds it (muted while the gate is shut, `near_speaking` after each frame), as in
dry run 1 (#201 diagnosis): the caller starts a 4.5 s sentence and 0.6 s later the far side's 3 s
read-out is ready to play. Before the fix the gate shut mid-sentence and cut it to under a second.
"""

from typing import Any

import numpy as np
import pytest

from kadem.codecs import anlam
from kadem.codecs.anlam import AnlamFields, Prosody
from kadem.edge import relay_client as rc
from kadem.gateway.fakephone import FakePhone
from kadem.gateway.leg import FRAME_BYTES, SAMPLE_RATE
from kadem.gateway.playout import PREBUFFER_S, Playout
from kadem.gateway.receiver import Receiver
from kadem.gateway.segmenter import EchoGate, Segmenter, Utterance

FRAME_S = 0.02


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class FakeSpeaker:
    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def speak(self, text: str, prosody: Prosody | None = None) -> bytes:
        return np.full(round(self.seconds * 24_000), 3000, dtype="<i2").tobytes()


def speech(seconds: float) -> np.ndarray:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    env = 0.25 + 0.75 * np.abs(np.sin(2 * np.pi * 4 * t))
    return (8000 * env * np.sin(2 * np.pi * 300 * t)).astype(np.int16)


def far_sentence() -> dict[str, Any]:
    payload = anlam.encode(
        AnlamFields(prosody=Prosody(rate=45, pitch=20, energy=120), text="avcılar değil")
    )
    return rc.frame("p-b-a", 0, 3, "utterance", payload, t_send_ms=0)


async def call(*, sentence_s: float, tts_s: float, tts_at: float, total_s: float) -> dict[str, Any]:
    """Run one phone for `total_s`: caller speaks from 0, the far sentence arrives at `tts_at`."""
    clock, gate = Clock(), EchoGate()
    phone = FakePhone(b"")
    rx = Receiver(
        phone, clock=clock, gate=gate, speaker=FakeSpeaker(tts_s), playout=Playout(comfort_db=None)
    )
    seg = Segmenter(SAMPLE_RATE)
    mic = speech(sentence_s).tobytes()
    cut: list[Utterance] = []
    tts_start: float | None = None
    sent = False
    for i in range(round(total_s / FRAME_S)):
        clock.t = i * FRAME_S
        frame = mic[i * FRAME_BYTES : (i + 1) * FRAME_BYTES]
        frame += bytes(FRAME_BYTES - len(frame))
        cut += seg.push(frame, muted=not gate.is_open(clock.t))  # as SenderLeg.push
        gate.near_speaking = seg.speaking
        if not sent and clock.t >= tts_at:
            await rx.handle(far_sentence())
            await rx.drain()
            sent = True
        before = len(phone.played)
        await rx.tick(clock.t)
        if tts_start is None and np.any(np.frombuffer(bytes(phone.played[before:]), "<i2")):
            tts_start = clock.t
    played = np.count_nonzero(np.frombuffer(bytes(phone.played), "<i2")) / SAMPLE_RATE
    await rx.close()
    return {"cut": cut, "tts_start": tts_start, "tts_played_s": played}


async def test_far_tts_waits_for_the_callers_sentence_and_it_goes_whole() -> None:
    out = await call(sentence_s=4.5, tts_s=3.0, tts_at=0.6, total_s=10.0)
    assert len(out["cut"]) == 1
    assert out["cut"][0].voiced_s == pytest.approx(4.5, abs=0.5)  # #201 criterion: +-0.5 s
    end = out["cut"][0].end_s
    assert out["tts_start"] is not None and out["tts_start"] >= end  # read after the turn
    assert out["tts_played_s"] == pytest.approx(3.0, abs=0.05)  # and read whole


async def test_far_tts_plays_at_once_when_the_caller_is_silent() -> None:
    out = await call(sentence_s=0.0, tts_s=3.0, tts_at=0.6, total_s=5.0)
    assert out["cut"] == []
    assert out["tts_start"] == pytest.approx(0.6 + PREBUFFER_S + 0.02, abs=0.05)  # prebuffer only
    assert out["tts_played_s"] == pytest.approx(3.0, abs=0.05)
