"""Issue #76: try the phone leg without the gateway (contract section 8.2).

  loop WAV OUT   a fake phone says WAV through a `PhoneLeg`; the echo it hears goes to OUT
  serve          AudioSocket echo server on 127.0.0.1: logs each call's UUID and audio frames
                 per second; dial its extension from a phone (or use `dial`) to hear yourself
  dial WAV OUT   play the PBX: call a running AudioSocket server with WAV, record the reply;
                 logs how long the call lasted and how much audio came back. Less audio than
                 call time means the gateway skipped playout slots (its event loop stalled,
                 see `skipped` in its `call down` line), not that the phone hung up early.

The port comes from `KADEM_GATEWAY_AUDIO_PORT` (default 9092) unless `--port` is given.

Usage: uv run python scripts/fake_phone.py serve
       uv run python scripts/fake_phone.py dial recordings/ornek.wav recordings/ornek.echo.wav
"""

import argparse
import asyncio
import logging
import time
from pathlib import Path

from kadem.gateway.audiosocket import AudioSocketLeg, serve
from kadem.gateway.fakephone import FakePhone, dial_audiosocket, read_wav_8k, write_wav_8k
from kadem.gateway.leg import PhoneLeg

log = logging.getLogger("fake_phone")


async def echo(leg: PhoneLeg) -> int:
    """Play every frame back to the caller, log the frame rate each second; return frames seen."""
    total, count, start = 0, 0, time.monotonic()
    async for frame in leg.frames():
        await leg.play(frame)
        total += 1
        count += 1
        if (now := time.monotonic()) - start >= 1.0:
            log.info("call %s: %.1f frames/s", leg.leg_id, count / (now - start))
            count, start = 0, now
    return total


async def run_loop(wav: Path, out: Path) -> None:
    phone = FakePhone(read_wav_8k(wav), leg_id=wav.stem)
    frames = await echo(phone)
    write_wav_8k(out, bytes(phone.played))
    log.info("%d frames looped, wrote %s", frames, out)


async def run_serve(port: int | None) -> None:
    async def handle(leg: AudioSocketLeg) -> None:
        await echo(leg)

    server = await serve(handle, port=port)
    log.info("AudioSocket echo on %s", ", ".join(str(s.getsockname()) for s in server.sockets))
    async with server:
        await server.serve_forever()


async def run_dial(wav: Path, out: Path, port: int | None) -> None:
    started = time.monotonic()
    received = await dial_audiosocket(read_wav_8k(wav), port=port)
    call_s = time.monotonic() - started
    write_wav_8k(out, received)
    log.info("call %.1f s, received %.1f s, wrote %s", call_s, len(received) / 16_000, out)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = parser.add_subparsers(dest="mode", required=True)
    loop = sub.add_parser("loop")
    loop.add_argument("wav", type=Path)
    loop.add_argument("out", type=Path)
    srv = sub.add_parser("serve")
    srv.add_argument("--port", type=int)
    dial = sub.add_parser("dial")
    dial.add_argument("wav", type=Path)
    dial.add_argument("out", type=Path)
    dial.add_argument("--port", type=int)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if args.mode == "loop":
        asyncio.run(run_loop(args.wav, args.out))
    elif args.mode == "serve":
        asyncio.run(run_serve(args.port))
    else:
        asyncio.run(run_dial(args.wav, args.out, args.port))


if __name__ == "__main__":
    main()
