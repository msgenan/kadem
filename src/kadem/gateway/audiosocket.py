"""Asterisk AudioSocket server: each TCP connection from the PBX is one phone leg (contract 8.2).

A message is `type` (u8), `length` (u16 big-endian), `payload`. The PBX sends the call UUID first
(`0x01`, 16 bytes), then 8 kHz signed linear audio (`0x10`) both ways, and `0x00` on hangup or
`0xff` on error. Other types (DTMF, other sample rates) are ignored. The gateway writes one 20 ms
audio message every 20 ms, silence when it has nothing to play, so the PBX's timing stays steady.
After a stall of the event loop it does not burst; the 20 ms slots it missed are counted
(`frames_skipped`) and logged with the caller frames it had to drop when the call goes down.
"""

import asyncio
import logging
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import NamedTuple

from kadem.gateway.leg import FRAME_BYTES, FRAME_MS, SAMPLE_RATE, split_frames

log = logging.getLogger(__name__)

KIND_HANGUP = 0x00
KIND_UUID = 0x01
KIND_DTMF = 0x03
KIND_AUDIO = 0x10
KIND_ERROR = 0xFF
HEADER_BYTES = 3
MAX_PAYLOAD = 4096  # one 20 ms audio message is 320 bytes; a longer payload means a broken stream
DEFAULT_PORT = 9092
FIRST_MESSAGE_S = 5.0  # the PBX sends the UUID right after connecting
INBOX_FRAMES = (
    50  # caller audio waiting for a slow consumer: 1 s, then the oldest frames are dropped
)
MAX_PLAY_BYTES = 30 * SAMPLE_RATE * 2  # 30 s of queued playback, then the oldest audio is dropped
FRAME_S = FRAME_MS / 1000
CLOSE_S = 2.0  # a PBX that stops reading must not keep a hangup waiting forever


class FrameError(ValueError):
    """The byte stream is not AudioSocket."""


class Message(NamedTuple):
    kind: int
    payload: bytes


def audio_port() -> int:
    return int(os.environ.get("KADEM_GATEWAY_AUDIO_PORT", DEFAULT_PORT))


def encode(kind: int, payload: bytes = b"") -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise FrameError(f"payload of {len(payload)} bytes is over {MAX_PAYLOAD}")
    return bytes([kind]) + len(payload).to_bytes(2, "big") + payload


def parse_header(header: bytes) -> tuple[int, int]:
    """`(kind, payload length)` from the 3 header bytes."""
    kind, length = header[0], int.from_bytes(header[1:3], "big")
    if length > MAX_PAYLOAD:
        raise FrameError(f"payload length {length} is over {MAX_PAYLOAD}")
    return kind, length


def parse_uuid(payload: bytes) -> str:
    if len(payload) != 16:
        raise FrameError(f"call UUID is {len(payload)} bytes, not 16")
    return str(uuid.UUID(bytes=payload))


async def read_message(reader: asyncio.StreamReader) -> Message | None:
    """Next message, or None when the stream ends cleanly between messages."""
    try:
        header = await reader.readexactly(HEADER_BYTES)
    except asyncio.IncompleteReadError as exc:
        if exc.partial:
            raise FrameError("stream ended inside a message header") from exc
        return None
    kind, length = parse_header(header)
    try:
        payload = await reader.readexactly(length)
    except asyncio.IncompleteReadError as exc:
        raise FrameError(
            f"stream ended {length - len(exc.partial)} bytes short of a payload"
        ) from exc
    return Message(kind, payload)


class AudioSocketLeg:
    """`PhoneLeg` over one AudioSocket connection; starts its read and paced write loops."""

    def __init__(
        self, leg_id: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._leg_id = leg_id
        self._reader = reader
        self._writer = writer
        self._inbox: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=INBOX_FRAMES + 1)
        self._outbox = bytearray()
        self._closed = False
        self._ignored: set[int] = set()
        self.frames_in = 0
        self.frames_dropped = 0  # caller frames the gateway did not take in time
        self.frames_out = 0
        self.frames_skipped = 0  # 20 ms slots the write loop missed (event loop stalled)
        self._tasks = (
            asyncio.create_task(self._read_loop()),
            asyncio.create_task(self._write_loop()),
        )

    @property
    def leg_id(self) -> str:
        return self._leg_id

    @property
    def closed(self) -> bool:
        return self._closed

    async def frames(self) -> AsyncIterator[bytes]:
        while (frame := await self._inbox.get()) is not None:
            yield frame
        self._push(None)  # a later `frames()` ends at once instead of waiting forever

    async def play(self, pcm: bytes) -> None:
        if self._closed:
            return
        self._outbox += pcm
        if (excess := len(self._outbox) - MAX_PLAY_BYTES) > 0:
            del self._outbox[:excess]

    async def hangup(self) -> None:
        await self._close(send_hangup=True)

    async def wait_closed(self) -> None:
        await asyncio.gather(*self._tasks)

    def _push(self, item: bytes | None) -> None:
        if self._inbox.full():
            self._inbox.get_nowait()
            self.frames_dropped += 1
        self._inbox.put_nowait(item)

    async def _read_loop(self) -> None:
        pending = bytearray()
        try:
            while (msg := await read_message(self._reader)) is not None:
                if msg.kind == KIND_AUDIO:
                    pending += msg.payload
                    for frame in split_frames(pending):
                        self.frames_in += 1
                        self._push(frame)
                elif msg.kind == KIND_HANGUP:
                    break
                elif msg.kind == KIND_ERROR:
                    log.warning("leg %s: PBX error %s", self._leg_id, msg.payload.hex() or "-")
                    break
                elif msg.kind not in self._ignored and msg.kind not in (KIND_UUID, KIND_DTMF):
                    # e.g. 0x12 slin16: the call stays up but no 8 kHz audio arrives (contract 8.2)
                    self._ignored.add(msg.kind)
                    log.warning("leg %s: ignoring message type 0x%02x", self._leg_id, msg.kind)
        except (FrameError, ConnectionError) as exc:
            log.warning("leg %s: %s", self._leg_id, exc)
        finally:
            await self._close(send_hangup=False)

    async def _write_loop(self) -> None:
        loop = asyncio.get_running_loop()
        due = loop.time()
        try:
            while not self._closed:
                frame = bytes(self._outbox[:FRAME_BYTES]).ljust(FRAME_BYTES, b"\0")
                del self._outbox[:FRAME_BYTES]
                self._writer.write(encode(KIND_AUDIO, frame))
                await self._writer.drain()
                self.frames_out += 1
                due += FRAME_S
                if (behind := loop.time() - due) > 10 * FRAME_S:  # stalled: restart, no burst
                    self.frames_skipped += int(behind / FRAME_S)
                    due = loop.time()
                await asyncio.sleep(max(0.0, due - loop.time()))
        except ConnectionError as exc:
            log.warning("leg %s: write failed: %s", self._leg_id, exc)
            await self._close(send_hangup=False)

    async def _close(self, *, send_hangup: bool) -> None:
        if self._closed:
            return
        self._closed = True
        self._push(None)
        try:
            if send_hangup:
                self._writer.write(encode(KIND_HANGUP))
                await asyncio.wait_for(self._writer.drain(), CLOSE_S)
            self._writer.close()
            await asyncio.wait_for(self._writer.wait_closed(), CLOSE_S)
        except TimeoutError:
            log.warning("leg %s: PBX is not reading, connection dropped", self._leg_id)
            self._writer.transport.abort()
        except ConnectionError:
            pass


LegHandler = Callable[[AudioSocketLeg], Awaitable[None]]


async def serve(
    handler: LegHandler, host: str = "127.0.0.1", port: int | None = None
) -> asyncio.Server:
    """Listen for the PBX; run `handler(leg)` per call and hang the leg up when it returns."""

    async def on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            first = await asyncio.wait_for(read_message(reader), FIRST_MESSAGE_S)
            if first is None or first.kind != KIND_UUID:
                raise FrameError("first message is not the call UUID")
            leg_id = parse_uuid(first.payload)
        except (FrameError, TimeoutError, ConnectionError) as exc:
            log.warning("AudioSocket connection refused: %s", exc)
            writer.close()
            return
        leg = AudioSocketLeg(leg_id, reader, writer)
        log.info("leg %s: call up", leg_id)
        try:
            await handler(leg)
        except Exception:
            log.exception("leg %s: handler failed", leg_id)
        finally:
            await leg.hangup()
            await leg.wait_closed()
            log.info(
                "leg %s: call down, %d frames in, %d dropped, %d out, %d skipped",
                leg_id,
                leg.frames_in,
                leg.frames_dropped,
                leg.frames_out,
                leg.frames_skipped,
            )

    return await asyncio.start_server(on_connect, host, audio_port() if port is None else port)
