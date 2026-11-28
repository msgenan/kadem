"""AudioSocket framing, the AudioSocket leg over real TCP, and the fake phone (change map 4.2-6)."""

import asyncio
import uuid
from pathlib import Path

import numpy as np
import pytest

from kadem.gateway.audiosocket import (
    KIND_AUDIO,
    KIND_ERROR,
    KIND_HANGUP,
    KIND_UUID,
    MAX_PAYLOAD,
    AudioSocketLeg,
    FrameError,
    Message,
    encode,
    parse_header,
    parse_uuid,
    read_message,
    serve,
)
from kadem.gateway.fakephone import FakePhone, dial_audiosocket, read_wav_8k, write_wav_8k
from kadem.gateway.leg import FRAME_BYTES, split_frames

CALL = uuid.UUID("12345678-1234-5678-1234-567812345678")


def reader_with(data: bytes, *, eof: bool = True) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    if eof:
        reader.feed_eof()
    return reader


async def read_all(reader: asyncio.StreamReader) -> list[Message]:
    out = []
    while (msg := await read_message(reader)) is not None:
        out.append(msg)
    return out


def tone(n_frames: int) -> bytes:
    t = np.arange(n_frames * FRAME_BYTES // 2) / 8000
    return (np.sin(2 * np.pi * 440 * t) * 8000).astype("<i2").tobytes()


def test_encode_layout() -> None:
    assert encode(KIND_HANGUP) == b"\x00\x00\x00"
    assert encode(KIND_AUDIO, b"\x01\x02") == b"\x10\x00\x02\x01\x02"
    assert encode(KIND_UUID, CALL.bytes)[:3] == b"\x01\x00\x10"
    assert parse_header(b"\xff\x01\x40") == (KIND_ERROR, 320)


async def test_round_trip_of_every_kind() -> None:
    audio = bytes(range(256)) + bytes(64)
    stream = (
        encode(KIND_UUID, CALL.bytes)
        + encode(KIND_AUDIO, audio)
        + encode(KIND_ERROR, b"\x02")
        + encode(KIND_HANGUP)
    )
    msgs = await read_all(reader_with(stream))
    assert msgs == [
        Message(KIND_UUID, CALL.bytes),
        Message(KIND_AUDIO, audio),
        Message(KIND_ERROR, b"\x02"),
        Message(KIND_HANGUP, b""),
    ]
    assert parse_uuid(msgs[0].payload) == str(CALL)


async def test_partial_reads_across_tcp_chunks() -> None:
    stream = encode(KIND_UUID, CALL.bytes) + encode(KIND_AUDIO, tone(1)) + encode(KIND_HANGUP)
    reader = asyncio.StreamReader()

    async def trickle() -> None:
        for i in range(len(stream)):
            reader.feed_data(stream[i : i + 1])
            await asyncio.sleep(0)
        reader.feed_eof()

    feeder = asyncio.create_task(trickle())
    msgs = await read_all(reader)
    await feeder
    assert [m.kind for m in msgs] == [KIND_UUID, KIND_AUDIO, KIND_HANGUP]
    assert msgs[1].payload == tone(1)


async def test_oversized_and_truncated_messages_are_rejected() -> None:
    with pytest.raises(FrameError):
        encode(KIND_AUDIO, bytes(MAX_PAYLOAD + 1))
    with pytest.raises(FrameError):
        await read_message(reader_with(b"\x10\xff\xff"))
    with pytest.raises(FrameError):
        await read_message(reader_with(b"\x10\x01"))  # header cut short
    with pytest.raises(FrameError):
        await read_message(reader_with(b"\x10\x01\x40" + bytes(100)))  # payload cut short
    assert await read_message(reader_with(b"")) is None
    with pytest.raises(FrameError):
        parse_uuid(bytes(15))


def test_split_frames_keeps_the_partial_tail() -> None:
    buffer = bytearray(range(250)) * 3  # 750 bytes = 2 frames + 110
    frames = split_frames(buffer)
    assert [len(f) for f in frames] == [FRAME_BYTES, FRAME_BYTES]
    assert len(buffer) == 750 - 2 * FRAME_BYTES


async def test_audiosocket_leg_echoes_over_tcp() -> None:
    seen: list[str] = []

    async def echo(leg: AudioSocketLeg) -> None:
        seen.append(leg.leg_id)
        async for frame in leg.frames():
            assert len(frame) == FRAME_BYTES
            await leg.play(frame)

    server = await serve(echo, port=0)
    port = server.sockets[0].getsockname()[1]
    speech = tone(10)
    async with server:
        received = await dial_audiosocket(speech, port=port, call_uuid=CALL, tail_s=0.3)
    assert seen == [str(CALL)]
    assert len(received) % FRAME_BYTES == 0
    assert speech in received  # echoed whole and in order, between frames of silence


async def test_audiosocket_leg_rechunks_odd_sized_audio() -> None:
    frames_seen: list[bytes] = []
    done = asyncio.Event()

    async def collect(leg: AudioSocketLeg) -> None:
        async for frame in leg.frames():
            frames_seen.append(frame)
        done.set()

    server = await serve(collect, port=0)
    port = server.sockets[0].getsockname()[1]
    speech = tone(3)
    async with server:
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(encode(KIND_UUID, CALL.bytes))
        writer.write(encode(KIND_AUDIO, speech[:100]) + encode(KIND_AUDIO, speech[100:]))
        writer.write(encode(KIND_HANGUP))
        await writer.drain()
        await asyncio.wait_for(done.wait(), 2.0)
        writer.close()
    assert b"".join(frames_seen) == speech


async def test_connection_without_uuid_first_is_refused() -> None:
    called = False

    async def handler(leg: AudioSocketLeg) -> None:
        nonlocal called
        called = True

    server = await serve(handler, port=0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(encode(KIND_AUDIO, tone(1)))
        await writer.drain()
        assert await asyncio.wait_for(reader.read(), 2.0) == b""
        writer.close()
    assert not called


async def test_fake_phone_loops_a_recording_through_a_leg() -> None:
    speech = tone(5)[: -7 * 2]  # not a whole number of frames
    phone = FakePhone(speech, realtime=False)
    frames = 0
    async for frame in phone.frames():
        await phone.play(frame)
        frames += 1
    assert frames == 5
    assert bytes(phone.played) == speech.ljust(5 * FRAME_BYTES, b"\0")
    assert phone.hung_up
    await phone.play(b"\x01\x00")  # after hangup nothing more is heard
    assert len(phone.played) == 5 * FRAME_BYTES


async def test_fake_phone_hangup_stops_frames() -> None:
    phone = FakePhone(tone(10), realtime=False)
    got = 0
    async for _ in phone.frames():
        got += 1
        if got == 3:
            await phone.hangup()
    assert got == 3


def test_wav_round_trip_resamples_to_8k(tmp_path: Path) -> None:
    import soundfile as sf

    t = np.arange(16_000) / 16_000
    sf.write(tmp_path / "in.wav", 0.5 * np.sin(2 * np.pi * 300 * t), 16_000)
    pcm = read_wav_8k(tmp_path / "in.wav")
    assert len(pcm) == 8_000 * 2
    write_wav_8k(tmp_path / "out.wav", pcm)
    assert read_wav_8k(tmp_path / "out.wav") == pcm
