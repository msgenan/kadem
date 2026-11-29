"""AudioSocket jitter buffer on the server, between Asterisk and the tunnel to a gateway.

Off by default: Asterisk talks to the tunnel port (9092/9093) directly. When it is on
(docs/server.md, "Titreme tamponu"), Asterisk connects to this proxy's local port instead and the
proxy dials the tunnel port for each call. Audio from the gateway crossed the Wi-Fi/SSH path after
the gateway paced it, so about 4 % of its frames arrive 40-120 ms late and Asterisk, which has no
buffer here, turns each gap into a hole in the RTP stream to the phone. The proxy holds the
gateway's audio `delay_s` (120 ms) behind the first frame and writes it to Asterisk one 20 ms frame
per slot on an absolute clock, so the slot times do not drift. Everything Asterisk sends to the
gateway is copied through byte for byte.

Decisions:
- Empty buffer at a slot (a frame later than `delay_s`): a silence frame is written, so the RTP
  stream stays continuous; the late frame plays in the next free slot, one frame later than planned.
- More than `delay_s + MAX_EXTRA_S` queued (late frames piled up, or the tunnel stalled and burst):
  the oldest frames are dropped down to `delay_s`, so the added delay stays bounded and never
  bursts.
- Messages from the gateway other than audio (hangup, error, anything else) keep their place in the
  stream and go out with the next slot without taking one; after a hangup or error the proxy closes.
- The gateway closing the connection: the queued audio is played out, then Asterisk's side is
  closed. Asterisk closing (hangup or error): the gateway's side is closed at once, queued audio is
  dropped.
- The tunnel port not answering: Asterisk's connection is closed at once, as if nothing listened
  there.

Stdlib only (plus the AudioSocket framing in this package), so the server's base install runs it:
`python -m kadem.gateway.asbuf --listen 9094 --upstream 9092`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import itertools
import logging
from collections import deque
from dataclasses import dataclass

from kadem.gateway.audiosocket import (
    CLOSE_S,
    FRAME_S,
    KIND_AUDIO,
    KIND_ERROR,
    KIND_HANGUP,
    FrameError,
    encode,
    read_message,
)
from kadem.gateway.leg import SILENCE, split_frames
from kadem.gateway.pacing import now, sleep_until

log = logging.getLogger(__name__)

HOST = "127.0.0.1"  # AudioSocket and the tunnels stay on loopback (docs/server.md)
DEFAULT_DELAY_S = 0.12  # covers the measured p99 of ~110 ms on the Mac <-> server path
MAX_EXTRA_S = 0.12  # queued audio over delay + this is dropped back to delay
CONNECT_S = 2.0
PIPE_CHUNK = 65536
_END = object()  # the gateway's stream ended


@dataclass
class Stats:
    frames_in: int = 0  # audio frames from the gateway
    frames_out: int = 0  # gateway frames written to Asterisk
    underruns: int = 0  # silence frames written because the next frame was not there yet
    trimmed: int = 0  # frames dropped because too much had piled up
    max_queued: int = 0  # most frames waiting at once


class JitterBuffer:
    """The gateway -> PBX stream in order: 20 ms audio frames and other messages, played by slot."""

    def __init__(self, delay_s: float = DEFAULT_DELAY_S, max_extra_s: float = MAX_EXTRA_S) -> None:
        self.delay_s = delay_s
        self.target_frames = round(delay_s / FRAME_S)
        self.max_frames = self.target_frames + round(max_extra_s / FRAME_S)
        self.stats = Stats()
        self.first_at: float | None = None  # when the first item came in (`now()` clock)
        self._items: deque[bytes | object] = deque()  # bytes = one frame, else an encoded message
        self._frames = 0
        self._pending = bytearray()
        self._arrived = asyncio.Event()

    @property
    def queued_frames(self) -> int:
        return self._frames

    async def first_item(self) -> float:
        """Wait for the first item; returns its arrival time."""
        await self._arrived.wait()
        assert self.first_at is not None
        return self.first_at

    def push_audio(self, payload: bytes) -> None:
        self._pending += payload
        for frame in split_frames(self._pending):
            self._items.append(frame)
            self._frames += 1
            self.stats.frames_in += 1
        if self._frames > self.max_frames:
            self._trim()
        self.stats.max_queued = max(self.stats.max_queued, self._frames)
        self._mark()

    def push_message(self, kind: int, payload: bytes = b"") -> None:
        self._items.append(_Message(encode(kind, payload), final=kind in (KIND_HANGUP, KIND_ERROR)))
        self._mark()

    def push_end(self) -> None:
        self._items.append(_END)
        self._mark()

    def take(self) -> tuple[list[bytes], bool]:
        """What to write in this slot (encoded messages, then one audio frame) and whether to close.

        An empty buffer gives one silence frame. Closing means everything before the end of the
        gateway's stream, or before its hangup/error, has been returned."""
        out: list[bytes] = []
        while self._items:
            item = self._items.popleft()
            if isinstance(item, bytes):
                self._frames -= 1
                self.stats.frames_out += 1
                out.append(encode(KIND_AUDIO, item))
                return out, False
            if item is _END:
                return out, True
            assert isinstance(item, _Message)
            out.append(item.data)
            if item.final:
                return out, True
        self.stats.underruns += 1
        out.append(encode(KIND_AUDIO, SILENCE))
        return out, False

    def _trim(self) -> None:
        while self._frames > self.target_frames and isinstance(self._items[0], bytes):
            self._items.popleft()
            self._frames -= 1
            self.stats.trimmed += 1

    def _mark(self) -> None:
        if self.first_at is None:
            self.first_at = now()
            self._arrived.set()


@dataclass(frozen=True)
class _Message:
    data: bytes
    final: bool


async def _fill(reader: asyncio.StreamReader, buf: JitterBuffer, call: int) -> None:
    """Gateway -> buffer until the gateway's stream ends."""
    try:
        while (msg := await read_message(reader)) is not None:
            if msg.kind == KIND_AUDIO:
                buf.push_audio(msg.payload)
                continue
            buf.push_message(msg.kind, msg.payload)
            if msg.kind in (KIND_HANGUP, KIND_ERROR):
                return
    except (FrameError, ConnectionError) as exc:
        log.warning("call %d: gateway stream: %s", call, exc)
    buf.push_end()


async def _play(buf: JitterBuffer, writer: asyncio.StreamWriter) -> None:
    """Buffer -> PBX, one slot every 20 ms on an absolute clock from first arrival + delay."""
    first = await buf.first_item()
    due = first + buf.delay_s
    await sleep_until(due)
    while True:
        out, close = buf.take()
        if out:
            writer.write(b"".join(out))
            await writer.drain()
        if close:
            return
        due += FRAME_S
        if now() - due > 10 * FRAME_S:  # stalled (PBX not reading): restart, no burst
            due = now()
        await sleep_until(due)


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """PBX -> gateway, byte for byte, until the PBX closes."""
    while chunk := await reader.read(PIPE_CHUNK):
        writer.write(chunk)
        await writer.drain()


async def _close(writer: asyncio.StreamWriter) -> None:
    try:
        writer.close()
        await asyncio.wait_for(writer.wait_closed(), CLOSE_S)
    except TimeoutError:
        writer.transport.abort()
    except (ConnectionError, OSError):
        pass


async def _session(
    pbx_reader: asyncio.StreamReader,
    pbx_writer: asyncio.StreamWriter,
    upstream_port: int,
    delay_s: float,
    call: int,
) -> None:
    try:
        gw_reader, gw_writer = await asyncio.wait_for(
            asyncio.open_connection(HOST, upstream_port), CONNECT_S
        )
    except (OSError, TimeoutError) as exc:
        log.warning("call %d: gateway port %d not answering: %s", call, upstream_port, exc)
        await _close(pbx_writer)
        return
    buf = JitterBuffer(delay_s)
    fill = asyncio.create_task(_fill(gw_reader, buf, call))
    pipe = asyncio.create_task(_pipe(pbx_reader, gw_writer))
    play = asyncio.create_task(_play(buf, pbx_writer))
    log.info("call %d: up (gateway port %d, %d ms buffer)", call, upstream_port, delay_s * 1000)
    try:
        done, _ = await asyncio.wait({pipe, play}, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if (exc := task.exception()) is not None and not isinstance(exc, ConnectionError):
                log.error("call %d: %r", call, exc)
    finally:
        for task in (fill, pipe, play):
            task.cancel()
        # already-logged or cancelled; any error must not skip closing the sockets below
        await asyncio.gather(fill, pipe, play, return_exceptions=True)
        await asyncio.gather(_close(gw_writer), _close(pbx_writer))
        s = buf.stats
        log.info(
            "call %d: down, %d frames in, %d out, %d underruns, %d trimmed, max queued %d ms",
            call,
            s.frames_in,
            s.frames_out,
            s.underruns,
            s.trimmed,
            round(s.max_queued * FRAME_S * 1000),
        )


async def serve(
    listen_port: int, upstream_port: int, delay_s: float = DEFAULT_DELAY_S
) -> asyncio.Server:
    """Listen for Asterisk on `listen_port`; each call dials `upstream_port` through the buffer."""
    calls = itertools.count(1)

    async def on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await _session(reader, writer, upstream_port, delay_s, next(calls))

    return await asyncio.start_server(on_connect, HOST, listen_port)


async def _main(listen_port: int, upstream_port: int, delay_s: float) -> None:
    server = await serve(listen_port, upstream_port, delay_s)
    log.info("asbuf: %s:%d -> %s:%d, %d ms", HOST, listen_port, HOST, upstream_port, delay_s * 1000)
    async with server:
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="AudioSocket jitter buffer between Asterisk and a gateway tunnel"
    )
    parser.add_argument("--listen", type=int, required=True, help="port Asterisk connects to")
    parser.add_argument("--upstream", type=int, required=True, help="tunnel port of the gateway")
    parser.add_argument("--delay-ms", type=int, default=round(DEFAULT_DELAY_S * 1000))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_main(args.listen, args.upstream, args.delay_ms / 1000))


if __name__ == "__main__":
    main()
