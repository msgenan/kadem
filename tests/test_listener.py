"""Temporary listener: text packets are printed, tier-3 utterances spoken, the call saved."""

from __future__ import annotations

import asyncio
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from kadem.codecs import anlam
from kadem.codecs.anlam import AnlamFields, Counts, Hazard, Location, Prosody
from kadem.codecs.opus import OpusEncoder
from kadem.edge import relay_client as rc
from kadem.edge.listener import Listener, describe

HERE = Location(4098100, 2872150)
TEXT = "bina çöktü üç kişi enkaz altında"
PROSODY = Prosody(rate=44, pitch=30, energy=150, emphasis=(False,) * 6)


class FakeSpeaker:
    def __init__(self) -> None:
        self.said: list[tuple[str, Prosody | None]] = []

    def speak(self, text: str, prosody: Prosody | None = None) -> bytes:
        self.said.append((text, prosody))
        return bytes(4800)  # 0.1 s


def test_describe_shows_fields_text_and_pacing() -> None:
    fields = AnlamFields(HERE, Counts(3, None, 3, Hazard.GAS), PROSODY, TEXT)
    line = describe("utterance", 3, 49, fields)
    assert "utterance 49 B (kademe 3)" in line and "konum 40.98100,28.72150" in line
    assert "kişi 3 yaralı ? mahsur 3" in line and "tehlike gaz" in line
    assert "hız 4.4 hece/sn" in line and "length_scale 1.25" in line
    assert line.endswith(f'"{TEXT}"')
    assert "konum" in describe("intro", 1, 14, AnlamFields(HERE, Counts()))


async def test_listener_speaks_tier3_and_saves_the_call(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    listener = Listener(tmp_path, speak=True, play=False)
    speaker = FakeSpeaker()
    listener._speaker = speaker
    call = {"call_id": "mac-1"}
    await listener.handle({"type": "call_incoming", **call, "tier": 1, "caller": {"id": "mac"}})
    (audio,) = OpusEncoder().encode_frames(bytes(2880))
    await listener.handle(rc.frame("mac-1", 1, 1, "audio", audio))
    intro = anlam.encode(AnlamFields(HERE, Counts()))
    await listener.handle(rc.frame("mac-1", 2, 1, "intro", intro))
    utt = anlam.encode(AnlamFields(HERE, Counts(3, None, 3), PROSODY, TEXT))
    await listener.handle(rc.frame("mac-1", 3, 1, "utterance", utt))  # tier 1: audio was heard
    await listener.handle(rc.frame("mac-1", 4, 3, "utterance", utt))  # tier 3: read aloud
    await listener.handle(rc.frame("mac-1", 5, 3, "utterance", b"\x07"))  # bad packet: skipped
    await asyncio.sleep(0.05)
    await listener.handle({"type": "hangup", **call})

    assert speaker.said == [(TEXT, PROSODY)]
    out = capsys.readouterr().out
    assert f'"{TEXT}"' in out and "bad utterance frame" in out
    assert (tmp_path / "mac-1-u1.wav").exists()
    pcm, sr = sf.read(tmp_path / "mac-1.wav", dtype="int16")
    # 60 ms Opus (less the decoder's first-frame delay) + 0.1 s speech
    assert sr == 24_000 and abs(np.asarray(pcm).size - (1440 + 2400)) <= 32
