"""Server-side AudioSocket jitter buffer: slot logic, and a jittered stream through real TCP."""

import asyncio
import itertools
import statistics
import uuid
from collections.abc import AsyncIterator

import pytest

from kadem.gateway import asbuf
from kadem.gateway.asbuf import JitterBuffer
from kadem.gateway.audiosocket import (
    KIND_AUDIO,
    KIND_DTMF,
    KIND_ERROR,
    KIND_HANGUP,
    KIND_UUID,
    Message,
    encode,
    read_message,
)
from kadem.gateway.leg import FRAME_BYTES, SILENCE
from kadem.gateway.pacing import now, sleep_until

CALL = uuid.UUID("12345678-1234-5678-1234-567812345678")


def frame(i: int) -> bytes:
    """A 20 ms frame whose bytes say which one it is."""
    return i.to_bytes(2, "big") * (FRAME_BYTES // 2)


def audio(i: int) -> bytes:
    return encode(KIND_AUDIO, frame(i))


# --- slot logic ---------------------------------------------------------------------------------


async def test_frames_come_out_in_order_one_per_slot() -> None:
    buf = JitterBuffer()
    for i in range(3):
        buf.push_audio(frame(i))
    assert [buf.take() for _ in range(3)] == [([audio(i)], False) for i in range(3)]
    assert buf.stats.frames_in == buf.stats.frames_out == 3
    assert buf.stats.underruns == 0


async def test_empty_slot_writes_silence_and_the_late_frame_plays_next() -> None:
    buf = JitterBuffer()
    buf.push_audio(frame(0))
    assert buf.take() == ([audio(0)], False)
    assert buf.take() == ([encode(KIND_AUDIO, SILENCE)], False)
    buf.push_audio(frame(1))
    assert buf.take() == ([audio(1)], False)
    assert buf.stats.underruns == 1


async def test_payloads_are_split_into_20ms_frames() -> None:
    buf = JitterBuffer()
    buf.push_audio(frame(0) + frame(1) + frame(2)[:100])
    assert buf.queued_frames == 2
    buf.push_audio(frame(2)[100:])
    assert [buf.take()[0] for _ in range(3)] == [[audio(0)], [audio(1)], [audio(2)]]


async def test_pile_up_over_the_limit_is_dropped_back_to_the_delay() -> None:
    buf = JitterBuffer(delay_s=0.12, max_extra_s=0.12)  # 6 frames, limit 12
    for i in range(12):
        buf.push_audio(frame(i))
    assert buf.queued_frames == 12 and buf.stats.trimmed == 0
    buf.push_audio(frame(12))  # 13 > 12: keep the newest 6
    assert buf.queued_frames == 6 and buf.stats.trimmed == 7
    assert buf.take() == ([audio(7)], False)


async def test_messages_keep_their_place_and_hangup_closes() -> None:
    buf = JitterBuffer()
    buf.push_audio(frame(0))
    buf.push_message(KIND_DTMF, b"5")
    buf.push_audio(frame(1))
    buf.push_message(KIND_HANGUP)
    buf.push_audio(frame(2))  # after the hangup: never played
    assert buf.take() == ([audio(0)], False)
    assert buf.take() == ([encode(KIND_DTMF, b"5"), audio(1)], False)
    assert buf.take() == ([encode(KIND_HANGUP)], True)


async def test_error_closes_and_end_closes_after_the_queue() -> None:
    buf = JitterBuffer()
    buf.push_message(KIND_ERROR, b"\x01")
    assert buf.take() == ([encode(KIND_ERROR, b"\x01")], True)
    buf = JitterBuffer()
    buf.push_audio(frame(0))
    buf.push_end()
    assert buf.take() == ([audio(0)], False)
    assert buf.take() == ([], True)


async def test_first_item_reports_arrival_time() -> None:
    buf = JitterBuffer()
    waiter = asyncio.create_task(buf.first_item())
    await asyncio.sleep(0)
    assert not waiter.done()
    before = now()
    buf.push_audio(frame(0))
    assert await waiter >= before


# --- through TCP: fake gateway <- asbuf <- fake Asterisk ----------------------------------------

N_FRAMES = 60
# Late frames as measured on the Wi-Fi/SSH path (40-100 ms); TCP keeps order, so later frames wait.
LATE_MS = {7: 45, 15: 100, 16: 80, 30: 60, 31: 95, 44: 40, 52: 100}


async def jittered_gateway(
    got: list[Message], sent_at: list[float]
) -> tuple[asyncio.Server, asyncio.Event]:
    """Gateway on a free port: sends N tagged frames paced 20 ms plus late frames, then hangs up."""
    done = asyncio.Event()

    async def on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async def collect() -> None:
            while (msg := await read_message(reader)) is not None:
                got.append(msg)

        collector = asyncio.create_task(collect())
        start = now()
        send_at = start
        for i in range(N_FRAMES):
            send_at = max(send_at, start + i * 0.02 + LATE_MS.get(i, 0) / 1000)
            await sleep_until(send_at)
            writer.write(audio(i))
            await writer.drain()
            sent_at.append(start + i * 0.02)  # when the gateway paced it, before the path delay
        writer.write(encode(KIND_HANGUP))
        await writer.drain()
        await collector
        writer.close()
        done.set()

    return await asyncio.start_server(on_connect, "127.0.0.1", 0), done


def port_of(server: asyncio.Server) -> int:
    return server.sockets[0].getsockname()[1]


async def test_jittered_stream_comes_out_paced_with_fixed_delay() -> None:
    got: list[Message] = []
    sent_at: list[float] = []
    gateway, gateway_done = await jittered_gateway(got, sent_at)
    proxy = await asbuf.serve(0, port_of(gateway), delay_s=0.12)
    reader, writer = await asyncio.open_connection("127.0.0.1", port_of(proxy))
    writer.write(encode(KIND_UUID, CALL.bytes) + encode(KIND_AUDIO, frame(99)))
    await writer.drain()

    out: list[tuple[float, Message]] = []
    async with asyncio.timeout(5):
        while (msg := await read_message(reader)) is not None:
            out.append((now(), msg))
    writer.close()
    async with asyncio.timeout(3):
        await gateway_done.wait()
    proxy.close()
    gateway.close()

    audio_out = [(t, m.payload) for t, m in out if m.kind == KIND_AUDIO]
    assert [p for _, p in audio_out] == [frame(i) for i in range(N_FRAMES)]  # no loss, no silence
    assert out[-1][1] == Message(KIND_HANGUP, b"")
    times = [t for t, _ in audio_out]
    gaps = sorted(b - a for a, b in itertools.pairwise(times))
    assert abs(statistics.median(gaps) - 0.02) < 0.003
    assert gaps[int(len(gaps) * 0.95)] < 0.028  # late frames no longer reach Asterisk late
    span = times[-1] - times[0]
    assert abs(span - (N_FRAMES - 1) * 0.02) < 0.015  # absolute clock: no drift
    delays = [t - s for t, s in zip(times, sent_at, strict=True)]
    assert 0.11 < statistics.median(delays) < 0.16
    # PBX -> gateway untouched
    assert got == [Message(KIND_UUID, CALL.bytes), Message(KIND_AUDIO, frame(99))]


async def test_pbx_hangup_closes_the_gateway_side() -> None:
    gateway_eof = asyncio.Event()

    async def endless(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async def stream() -> None:
            while True:
                writer.write(audio(0))
                await writer.drain()
                await asyncio.sleep(0.02)

        streamer = asyncio.create_task(stream())
        while await read_message(reader) is not None:
            pass
        gateway_eof.set()
        streamer.cancel()
        writer.close()

    gateway = await asyncio.start_server(endless, "127.0.0.1", 0)
    proxy = await asbuf.serve(0, port_of(gateway))
    reader, writer = await asyncio.open_connection("127.0.0.1", port_of(proxy))
    writer.write(encode(KIND_UUID, CALL.bytes))
    await writer.drain()
    async with asyncio.timeout(2):
        assert (await read_message(reader)) == Message(KIND_AUDIO, frame(0))
    writer.write(encode(KIND_HANGUP))
    writer.close()
    async with asyncio.timeout(2):
        await gateway_eof.wait()
    proxy.close()
    gateway.close()


async def test_gateway_close_plays_out_the_queue_then_closes_pbx() -> None:
    async def short(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"".join(audio(i) for i in range(3)))
        await writer.drain()
        writer.close()

    gateway = await asyncio.start_server(short, "127.0.0.1", 0)
    proxy = await asbuf.serve(0, port_of(gateway))
    reader, writer = await asyncio.open_connection("127.0.0.1", port_of(proxy))
    writer.write(encode(KIND_UUID, CALL.bytes))
    async with asyncio.timeout(2):
        got = [m async for m in messages(reader)]
    assert got == [Message(KIND_AUDIO, frame(i)) for i in range(3)]
    writer.close()
    proxy.close()
    gateway.close()


async def test_gateway_port_not_listening_closes_pbx_at_once() -> None:
    free = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    dead_port = port_of(free)
    free.close()
    await free.wait_closed()
    proxy = await asbuf.serve(0, dead_port)
    reader, writer = await asyncio.open_connection("127.0.0.1", port_of(proxy))
    writer.write(encode(KIND_UUID, CALL.bytes))
    async with asyncio.timeout(2):
        assert await reader.read() == b""
    writer.close()
    proxy.close()


async def messages(reader: asyncio.StreamReader) -> AsyncIterator[Message]:
    while (msg := await read_message(reader)) is not None:
        yield msg


async def test_unexpected_error_still_closes_both_sides(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bug inside the slot loop must not leave the call's sockets open."""
    gateway_eof = asyncio.Event()

    async def idle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(audio(0))
        await writer.drain()
        while await reader.read(65536):
            pass
        gateway_eof.set()
        writer.close()

    def broken(self: JitterBuffer) -> tuple[list[bytes], bool]:
        raise ValueError("bug")

    monkeypatch.setattr(JitterBuffer, "take", broken)
    gateway = await asyncio.start_server(idle, "127.0.0.1", 0)
    proxy = await asbuf.serve(0, port_of(gateway), delay_s=0.02)
    reader, writer = await asyncio.open_connection("127.0.0.1", port_of(proxy))
    writer.write(encode(KIND_UUID, CALL.bytes))
    await writer.drain()
    async with asyncio.timeout(2):
        assert await reader.read() == b""  # PBX side closed
        await gateway_eof.wait()  # gateway side closed
    writer.close()
    proxy.close()
    gateway.close()
