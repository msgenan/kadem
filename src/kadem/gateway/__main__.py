"""`python -m kadem.gateway --name a --peer-to b`: one gateway of a pair (contract 8).

The gateway whose name sorts first uses the `call` route (its phone dials the far side), the
other one `meet` (its phone waits for the far side), unless `--mode` says otherwise. Extensions
default to the gateway names, so `--name a --peer-to b` dials extension `b` at gateway B, which
serves extension `b`. The relay comes from `KADEM_RELAY_URL`, the AudioSocket port from
`KADEM_GATEWAY_AUDIO_PORT` (default 9092; a second gateway on the same machine uses 9093).
Tier 1's wide Opus rate (contract 8.4) comes from `--opus-wide-kbps` or `KADEM_OPUS_WIDE_KBPS`
(default 16; 12 for a comparison; 6 turns it off and tier 1 stays at its 6 kbps floor). Tier 2's
wide step is on by default (`--mimi-wide-k` or `KADEM_MIMI_WIDE_K`, default 16): 16 Mimi codebooks
while the link carries them, 8 otherwise; 8 turns it off (contract 8.4, #174, #187).

Try it without a PBX (two terminals per gateway, one for the fake phone):
  uv run python -m kadem.relay
  KADEM_GATEWAY_AUDIO_PORT=9092 uv run python -m kadem.gateway --name a --peer-to b
  KADEM_GATEWAY_AUDIO_PORT=9093 uv run python -m kadem.gateway --name b --peer-to a
  uv run python scripts/fake_phone.py dial in-b.wav out-b.wav --port 9093
  uv run python scripts/fake_phone.py dial in-a.wav out-a.wav --port 9092
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os

from kadem.codecs.bitpack import NUM_CODEBOOKS, WIDE_CODEBOOKS
from kadem.codecs.opus import WIDE_BITRATE
from kadem.gateway import audiosocket
from kadem.gateway.app import Gateway, GatewayConfig
from kadem.gateway.mimi_pool import DEFAULT_STREAMS, MimiPool
from kadem.gateway.pacing import fine_timer
from kadem.gateway.pairing import Route


def parse_config(argv: list[str] | None = None) -> tuple[GatewayConfig, argparse.Namespace]:
    parser = argparse.ArgumentParser(
        prog="python -m kadem.gateway",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--name", required=True, help="this gateway (relay peer gw-<name>)")
    parser.add_argument("--peer-to", required=True, help="the far gateway's name")
    parser.add_argument(
        "--mode", choices=("call", "meet"), help="default: call if name sorts first"
    )
    parser.add_argument("--ext", help="this gateway's extension (default: its name)")
    parser.add_argument("--dial", help="call mode: the far extension (default: the far name)")
    parser.add_argument("--kadem", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--audio-port", type=int, default=None, help="AudioSocket TCP port")
    parser.add_argument("--relay", help="relay URL (default: KADEM_RELAY_URL)")
    parser.add_argument("--mimi-streams", type=int, default=DEFAULT_STREAMS)
    parser.add_argument("--no-warm", action="store_true", help="load models on first use")
    parser.add_argument(
        "--opus-wide-kbps",
        type=float,
        default=float(os.environ.get("KADEM_OPUS_WIDE_KBPS") or WIDE_BITRATE / 1000),
        help="wide tier-1 rate, e.g. 16 or 12 (default: KADEM_OPUS_WIDE_KBPS or 16; 6: off)",
    )
    parser.add_argument(
        "--mimi-wide-k",
        type=int,
        default=int(os.environ.get("KADEM_MIMI_WIDE_K") or WIDE_CODEBOOKS),
        help="tier 2's wide codebook count, 8-16 (default: KADEM_MIMI_WIDE_K or 16: on; 8: off)",
    )
    args = parser.parse_args(argv)
    if not NUM_CODEBOOKS <= args.mimi_wide_k <= WIDE_CODEBOOKS:
        parser.error(f"--mimi-wide-k must be {NUM_CODEBOOKS}-{WIDE_CODEBOOKS}")
    if args.name == args.peer_to:
        parser.error("--name and --peer-to must differ")
    mode = args.mode or ("call" if args.name < args.peer_to else "meet")
    dial = (args.dial or args.peer_to) if mode == "call" else None
    route = Route(extension=args.ext or args.name, mode=mode, dial=dial)
    cfg = GatewayConfig(
        name=args.name,
        far=args.peer_to,
        route=route,
        kadem=args.kadem,
        audio_port=args.audio_port or audiosocket.audio_port(),
        mimi_streams=args.mimi_streams,
        opus_wide_kbps=args.opus_wide_kbps,
        mimi_wide_k=args.mimi_wide_k,
        **({"relay_url": args.relay} if args.relay else {}),
    )
    return cfg, args


def main(argv: list[str] | None = None) -> None:
    cfg, args = parse_config(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    from kadem.codecs.tts import Speaker

    gateway = Gateway(
        cfg, speaker=Speaker(), mimi=MimiPool(cfg.mimi_streams, codebooks=cfg.mimi_wide_k)
    )
    logging.getLogger("kadem.gateway").info(
        "gw-%s: route %s, extension %s, kadem %s",
        cfg.name,
        cfg.route.mode,
        cfg.route.extension,
        "on" if cfg.kadem else "off",
    )
    with fine_timer(), contextlib.suppress(KeyboardInterrupt):
        asyncio.run(gateway.run(warm=not args.no_warm))


if __name__ == "__main__":
    main()
