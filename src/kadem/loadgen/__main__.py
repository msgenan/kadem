"""`python -m kadem.loadgen`: 40 synthetic callers dial 112 over one link (contract section 7).

Each caller is its own relay peer on `--link`. Run `--link kapali --kadem off` and
`--link acik --kadem on` side by side to compare. The relay address comes from `KADEM_RELAY_URL`.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from kadem.edge.relay_client import relay_url
from kadem.loadgen.caller import (
    HOLD_S,
    MAX_TRIES,
    REDIAL_S,
    MimiPool,
    RunConfig,
    load_scenario,
    run_caller,
    summarize,
    tier_order,
)

DEFAULT_SCENARIO = Path("data/scenario/callers.json")
DEFAULT_TRANSCRIPTS = Path("data/scenario/transcripts.json")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m kadem.loadgen", description=__doc__)
    p.add_argument("--link", required=True, help="relay link name, e.g. kapali or acik")
    p.add_argument(
        "--to",
        default="112",
        help="callee peer, e.g. gw-b with --link a-b to load the gateway (default: %(default)s)",
    )
    p.add_argument("--kadem", required=True, choices=("on", "off"))
    p.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    p.add_argument(
        "--transcripts",
        type=Path,
        default=DEFAULT_TRANSCRIPTS,
        help="pre-computed Whisper texts for tier 3, used where present (default: %(default)s)",
    )
    p.add_argument("--relay", default=None, help="relay URL (default: KADEM_RELAY_URL)")
    p.add_argument("--count", type=int, default=None, help="only the first N callers")
    p.add_argument("--stagger-ms", type=int, default=50, help="delay between caller starts")
    p.add_argument("--hold-s", type=float, default=HOLD_S, help="min call length, tiers 1-2")
    p.add_argument("--max-tries", type=int, default=MAX_TRIES)
    p.add_argument("--redial-s", type=float, default=REDIAL_S)
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


async def run(args: argparse.Namespace) -> str:
    kadem = args.kadem == "on"
    callers = load_scenario(args.scenario, args.transcripts)[: args.count]
    mimi = MimiPool() if kadem else None
    has_mimi = await mimi.load() if mimi is not None else False
    cfg = RunConfig(
        relay_url=args.relay or relay_url(),
        link=args.link,
        to=args.to,
        kadem=kadem,
        tiers=tier_order(kadem, has_mimi),
        hold_s=args.hold_s,
        max_tries=args.max_tries,
        redial_s=args.redial_s,
    )
    logging.getLogger(__name__).info(
        "%d callers on %s, tiers %s", len(callers), cfg.link, cfg.tiers
    )
    results = await asyncio.gather(
        *(
            run_caller(c, cfg, i * args.stagger_ms / 1000, mimi if has_mimi else None)
            for i, c in enumerate(callers)
        )
    )
    return summarize(cfg.link, kadem, results)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    print(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
