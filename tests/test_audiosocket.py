"""AudioSocket framing, the AudioSocket leg over real TCP, and the fake phone (change map 4.2-6)."""

import asyncio
import logging
import time
import uuid
from pathlib import Path
from typing import cast

import numpy as np
import pytest

from kadem.gateway import audiosocket
from kadem.gateway.audiosocket import (
    INBOX_FRAMES,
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
    # Echoed whole and in order. The leg writes a silent frame whenever its outbox is empty, so a
    # late frame (busy test machine, or Windows timers ticking at 15.6 ms against 20 ms pacing) can
    # put silence mid-echo; compare the voiced frames.
    out = [received[i : i + FRAME_BYTES] for i in range(0, len(received), FRAME_BYTES)]
    assert b"".join(f for f in out if any(f)) == speech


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


async def call(port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(encode(KIND_UUID, CALL.bytes))
    await writer.drain()
    return reader, writer


async def kinds_until_hangup(reader: asyncio.StreamReader) -> list[int]:
    kinds = []
    while (msg := await asyncio.wait_for(read_message(reader), 2.0)) is not None:
        kinds.append(msg.kind)
        if msg.kind == KIND_HANGUP:
            break
    return kinds


async def test_gateway_hangup_reaches_the_pbx_and_ends_the_dial_early() -> None:
    async def hang_up_after_three(leg: AudioSocketLeg) -> None:
        n = 0
        async for _ in leg.frames():
            n += 1
            if n == 3:
                await leg.hangup()
                await leg.hangup()  # twice is fine

    server = await serve(hang_up_after_three, port=0)
    port = server.sockets[0].getsockname()[1]
    start = time.monotonic()
    async with server:
        await dial_audiosocket(tone(100), port=port, tail_s=0)  # 2 s if nobody hangs up
    assert time.monotonic() - start < 1.5


async def test_failing_handler_still_hangs_the_call_up() -> None:
    async def broken(leg: AudioSocketLeg) -> None:
        raise RuntimeError("boom")

    server = await serve(broken, port=0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        reader, writer = await call(port)
        assert (await kinds_until_hangup(reader))[-1] == KIND_HANGUP
        writer.close()


async def test_pbx_dropping_the_connection_ends_frames() -> None:
    ended = asyncio.Event()

    async def wait_for_end(leg: AudioSocketLeg) -> None:
        async for _ in leg.frames():
            pass
        ended.set()

    server = await serve(wait_for_end, port=0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        _, writer = await call(port)
        writer.write(encode(KIND_AUDIO, tone(2)))
        await writer.drain()
        writer.transport.abort()  # no hangup message, like a dead tunnel
        await asyncio.wait_for(ended.wait(), 2.0)


async def test_silence_is_written_every_20_ms_when_nothing_plays() -> None:
    async def listen_only(leg: AudioSocketLeg) -> None:
        async for _ in leg.frames():
            pass

    server = await serve(listen_only, port=0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        reader, writer = await call(port)
        msgs = []
        start = time.monotonic()
        while time.monotonic() - start < 0.5:
            msgs.append(await asyncio.wait_for(read_message(reader), 1.0))
        writer.write(encode(KIND_HANGUP))
        await writer.drain()
        writer.close()
    assert all(m == Message(KIND_AUDIO, bytes(FRAME_BYTES)) for m in msgs)
    assert 15 <= len(msgs) <= 40  # 25 at 50 per second; loose for slow CI


async def test_a_stalled_loop_is_counted_as_skipped_slots_not_burst(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#137: a gateway whose event loop stalls 0.5 s cannot write those 25 slots. It must not burst
    them afterwards (the PBX would hear them late), and the call-down line must say so: the fake
    phone then gets less audio than call time, which once looked like an early hangup."""
    legs: list[AudioSocketLeg] = []

    async def stall_once(leg: AudioSocketLeg) -> None:
        legs.append(leg)
        stalled = False
        async for _ in leg.frames():
            if not stalled:
                stalled = True
                time.sleep(0.5)  # the whole loop blocked, like a thread hogging the GIL

    server = await serve(stall_once, port=0)
    port = server.sockets[0].getsockname()[1]
    caplog.set_level(logging.INFO, logger="kadem.gateway.audiosocket")
    async with server:
        reader, writer = await call(port)
        writer.write(encode(KIND_AUDIO, tone(1)))
        await writer.drain()
        await asyncio.wait_for(read_message(reader), 1.0)  # the stall is over
        start = time.monotonic()
        n = 0
        while time.monotonic() - start < 0.2:
            await asyncio.wait_for(read_message(reader), 1.0)
            n += 1
        writer.write(encode(KIND_HANGUP))
        await writer.drain()
        writer.close()
        async with asyncio.timeout(2.0):
            while "call down" not in caplog.text:
                await asyncio.sleep(0.01)
    assert n <= 20  # about 10 in 0.2 s: paced, the 25 missed slots are not sent in a burst
    assert 15 <= legs[0].frames_skipped <= 30
    assert f"{legs[0].frames_skipped} skipped" in caplog.text


async def test_slow_consumer_keeps_the_newest_second() -> None:
    got: list[bytes] = []
    stats: dict[str, int] = {}

    async def slow(leg: AudioSocketLeg) -> None:
        await asyncio.sleep(0.3)
        async for frame in leg.frames():
            got.append(frame)
        stats.update(frames_in=leg.frames_in, dropped=leg.frames_dropped)

    server = await serve(slow, port=0)
    port = server.sockets[0].getsockname()[1]
    frames = [bytes([i]) * FRAME_BYTES for i in range(120)]
    async with server:
        _, writer = await call(port)
        writer.write(b"".join(encode(KIND_AUDIO, f) for f in frames) + encode(KIND_HANGUP))
        await writer.drain()
        await asyncio.sleep(0.6)
        writer.close()
    assert got == frames[-INBOX_FRAMES:]
    assert stats == {"frames_in": 120, "dropped": 120 - INBOX_FRAMES}


async def test_frames_after_the_call_ended_returns_at_once() -> None:
    second: list[bytes] = []
    done = asyncio.Event()

    async def twice(leg: AudioSocketLeg) -> None:
        async for _ in leg.frames():
            pass
        second.extend([f async for f in leg.frames()])
        done.set()

    server = await serve(twice, port=0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        _, writer = await call(port)
        writer.write(encode(KIND_HANGUP))
        await writer.drain()
        await asyncio.wait_for(done.wait(), 1.0)
        writer.close()
    assert second == []


async def test_other_audio_kinds_are_ignored_with_one_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    got: list[bytes] = []
    done = asyncio.Event()

    async def collect(leg: AudioSocketLeg) -> None:
        got.extend([f async for f in leg.frames()])
        done.set()

    server = await serve(collect, port=0)
    port = server.sockets[0].getsockname()[1]
    caplog.set_level(logging.WARNING, logger="kadem.gateway.audiosocket")
    async with server:
        _, writer = await call(port)
        for _ in range(3):
            writer.write(encode(0x12, bytes(640)))  # 16 kHz slin from a newer Asterisk
        writer.write(encode(0x03, b"5") + encode(KIND_AUDIO, tone(1)) + encode(KIND_HANGUP))
        await writer.drain()
        await asyncio.wait_for(done.wait(), 1.0)
        writer.close()
    assert got == [tone(1)]
    warnings = [r.getMessage() for r in caplog.records if "ignoring" in r.getMessage()]
    assert len(warnings) == 1 and "0x12" in warnings[0]


class _StuckTransport:
    aborted = False

    def abort(self) -> None:
        self.aborted = True


class _StuckWriter:
    """A PBX that stopped reading: drain and close never finish."""

    def __init__(self) -> None:
        self.transport = _StuckTransport()

    def write(self, data: bytes) -> None:
        pass

    async def drain(self) -> None:
        await asyncio.Event().wait()

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        await asyncio.Event().wait()


async def test_hangup_does_not_wait_forever_on_a_pbx_that_stopped_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(audiosocket, "CLOSE_S", 0.05)
    writer = _StuckWriter()
    leg = AudioSocketLeg("stuck", reader_with(b"", eof=False), cast(asyncio.StreamWriter, writer))
    await asyncio.wait_for(leg.hangup(), 1.0)
    assert leg.closed and writer.transport.aborted
    for task in leg._tasks:  # pyright: ignore[reportPrivateUsage]
        task.cancel()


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
