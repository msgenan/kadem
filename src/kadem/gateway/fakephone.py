"""Fake phones for tests and the PBX-less fallback demo (contract section 8.2).

`FakePhone` is a `PhoneLeg` that says a recording and keeps what it was played. `dial_audiosocket`
plays the PBX's part instead: it connects to a gateway's AudioSocket port like Asterisk would, so
the AudioSocket server can be tried without a PBX.
"""

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import numpy as np
import soundfile as sf

from kadem.gateway.audiosocket import (
    FRAME_S,
    KIND_AUDIO,
    KIND_HANGUP,
    KIND_UUID,
    FrameError,
    audio_port,
    encode,
    read_message,
)
from kadem.gateway.leg import FRAME_BYTES, SAMPLE_RATE


def read_wav_8k(path: Path) -> bytes:
    """Any WAV as 8 kHz s16le mono PCM. Linear resampling: good enough for a test phone."""
    audio, sr = sf.read(path, dtype="float32", always_2d=True)
    mono = audio.mean(axis=1)
    if sr != SAMPLE_RATE:
        n_out = round(len(mono) * SAMPLE_RATE / sr)
        mono = np.interp(np.linspace(0, len(mono) - 1, n_out), np.arange(len(mono)), mono)
    return np.clip(np.round(mono * 32768), -32768, 32767).astype("<i2").tobytes()


def write_wav_8k(path: Path, pcm: bytes) -> None:
    sf.write(path, np.frombuffer(pcm, dtype="<i2"), SAMPLE_RATE, subtype="PCM_16")


async def _pace(due: float) -> float:
    loop = asyncio.get_running_loop()
    due += FRAME_S
    await asyncio.sleep(max(0.0, due - loop.time()))
    return due


class FakePhone:
    """A caller who says `pcm` (20 ms frames, last one padded with silence) and then hangs up."""

    def __init__(self, pcm: bytes, leg_id: str = "fake", *, realtime: bool = True) -> None:
        self._pcm = pcm
        self._leg_id = leg_id
        self.realtime = realtime
        self.played = bytearray()
        self.hung_up = False

    @property
    def leg_id(self) -> str:
        return self._leg_id

    async def frames(self) -> AsyncIterator[bytes]:
        due = asyncio.get_running_loop().time()
        for i in range(0, len(self._pcm), FRAME_BYTES):
            if self.hung_up:
                return
            yield self._pcm[i : i + FRAME_BYTES].ljust(FRAME_BYTES, b"\0")
            if self.realtime:
                due = await _pace(due)
            else:
                await asyncio.sleep(0)
        self.hung_up = True

    async def play(self, pcm: bytes) -> None:
        if not self.hung_up:
            self.played += pcm

    async def hangup(self) -> None:
        self.hung_up = True


async def dial_audiosocket(
    pcm: bytes,
    host: str = "127.0.0.1",
    port: int | None = None,
    call_uuid: uuid.UUID | None = None,
    tail_s: float = 1.0,
) -> bytes:
    """Act as the PBX for one call: send the UUID, stream `pcm` then `tail_s` of silence in real
    time, hang up.

    Returns the audio the gateway sent back. Stops early if the gateway hangs up.
    """
    reader, writer = await asyncio.open_connection(host, audio_port() if port is None else port)
    received = bytearray()

    async def receive() -> None:
        while (msg := await read_message(reader)) is not None:
            if msg.kind == KIND_AUDIO:
                received.extend(msg.payload)
            elif msg.kind == KIND_HANGUP:
                return

    rx = asyncio.create_task(receive())
    try:
        writer.write(encode(KIND_UUID, (call_uuid or uuid.uuid4()).bytes))
        speech = pcm + bytes(round(tail_s * SAMPLE_RATE) * 2)
        due = asyncio.get_running_loop().time()
        for i in range(0, len(speech), FRAME_BYTES):
            if rx.done():
                break
            writer.write(encode(KIND_AUDIO, speech[i : i + FRAME_BYTES].ljust(FRAME_BYTES, b"\0")))
            await writer.drain()
            due = await _pace(due)
        with contextlib.suppress(ConnectionError):
            writer.write(encode(KIND_HANGUP))
            await writer.drain()
        with contextlib.suppress(TimeoutError, FrameError, ConnectionError):
            await asyncio.wait_for(rx, 2.0)
    finally:
        rx.cancel()
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()
    return bytes(received)
