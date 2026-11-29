"""Issue #108: drive relay links on a timeline for stage scene 1 (tier 1 -> 2 -> 3 -> 2 -> 1).

Each step sets links with `PUT /api/links/{name}` (contract 4.4), then waits its duration.
Press Enter to jump to the next step early; with `--manual` a step lasts until Enter is pressed.

The schedule comes from `--steps` (`seconds:kbps[:loss_pct[:latency_ms]]`, comma separated), from a
JSON file (`--schedule`, a list of `{"süre_s", "link_kbps", "loss"?, "latency_ms"?}`; `sure_s` also
works), or defaults to 64 -> 10 -> 4 -> 0.6 -> 4 -> 64 kbps, 20 s each but
40 s for the last 64 kbps step. The relay address comes from
`KADEM_RELAY_URL` (a `ws://` URL is turned into `http://`) unless `--relay` is given.

A failing PUT is tried 3 times; a link that still fails gets a warning on stderr and keeps its
previous value, and the schedule goes on. Steps keep their length however long the PUTs take.

A field a step leaves out keeps its previous value on the relay (a 5 % loss from a rehearsal would
stay on the next 64 kbps step). The default schedule therefore sets every step to 0 % loss and a
20 ms latency (the stage value, #144, and the relay's default since #155); write both in your own
`--steps` / `--schedule` when it matters.

Usage: uv run python scripts/stage_link.py --dry-run
       uv run python scripts/stage_link.py --links a-b,b-a --manual
       uv run python scripts/stage_link.py --steps 10:64,10:3,10:0.6:5
"""

import argparse
import json
import math
import os
import queue
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_RELAY_URL = "ws://127.0.0.1:8800"
DEFAULT_LINKS = ("a-b", "b-a")
DEFAULT_LOSS_PCT = 0
DEFAULT_LATENCY_MS = 20  # stage value (#144), also the relay's default since #155 (contract 4.4)
# The last 64 kbps step lasts 40 s so the widening back to tier 1 shows on stage.
DEFAULT_STEPS = ",".join(
    f"{secs}:{kbps}:{DEFAULT_LOSS_PCT}:{DEFAULT_LATENCY_MS}"
    for secs, kbps in (
        (20, "64"),
        (20, "10"),
        (20, "4"),
        (20, "0.6"),
        (20, "4"),
        (40, "64"),
    )
)
HTTP_TIMEOUT_S = 2.0
# A PUT that fails (tunnel hiccup in rehearsal 2) is tried again; a link that still fails is
# skipped with a warning and the schedule goes on, so one bad PUT never freezes the scene.
PUT_ATTEMPTS = 3
PUT_RETRY_WAIT_S = 0.3


@dataclass(frozen=True)
class Step:
    duration_s: float
    link_kbps: float
    loss_pct: float | None = None
    latency_ms: int | None = None

    def __post_init__(self) -> None:
        values = (self.duration_s, self.link_kbps, self.loss_pct, self.latency_ms)
        if not all(v is None or math.isfinite(v) for v in values):
            raise ValueError(f"step values must be finite numbers, got {values}")
        if self.duration_s < 0:
            raise ValueError(f"step duration must be >= 0, got {self.duration_s}")
        if self.link_kbps <= 0:
            raise ValueError(f"link_kbps must be > 0, got {self.link_kbps}")
        if self.loss_pct is not None and not 0 <= self.loss_pct <= 100:
            raise ValueError(f"loss must be within 0..100, got {self.loss_pct}")
        if self.latency_ms is not None and self.latency_ms < 0:
            raise ValueError(f"latency_ms must be >= 0, got {self.latency_ms}")

    def body(self) -> dict[str, Any]:
        """The PUT body: only the fields this step sets (contract 4.4 field names)."""
        out: dict[str, Any] = {"link_kbps": self.link_kbps}
        if self.loss_pct is not None:
            out["loss_pct"] = self.loss_pct
        if self.latency_ms is not None:
            out["latency_ms"] = self.latency_ms
        return out


def _num(text: str) -> float:
    return float(text)


def parse_steps(spec: str) -> list[Step]:
    """`"20:64,20:3,20:0.6:5:120"` -> steps (seconds:kbps[:loss_pct[:latency_ms]])."""
    steps: list[Step] = []
    for item in spec.split(","):
        if not item.strip():
            continue
        parts = item.split(":")
        if not 2 <= len(parts) <= 4:
            raise ValueError(f"bad step {item!r}: want seconds:kbps[:loss[:latency_ms]]")
        loss = _num(parts[2]) if len(parts) > 2 and parts[2].strip() else None
        latency = int(_num(parts[3])) if len(parts) > 3 and parts[3].strip() else None
        steps.append(Step(_num(parts[0]), _num(parts[1]), loss, latency))
    if not steps:
        raise ValueError("schedule has no steps")
    return steps


def steps_from_json(data: Any) -> list[Step]:
    """A JSON list of `{"süre_s"|"sure_s", "link_kbps", "loss"?, "latency_ms"?}` -> steps."""
    if not isinstance(data, list) or not data:
        raise ValueError("schedule JSON must be a non-empty list of steps")
    steps: list[Step] = []
    for i, raw in enumerate(data):
        if not isinstance(raw, dict):
            raise ValueError(f"step {i} is not an object")
        duration = raw.get("süre_s", raw.get("sure_s"))
        if duration is None or "link_kbps" not in raw:
            raise ValueError(f"step {i} needs süre_s and link_kbps")
        loss = raw.get("loss")
        latency = raw.get("latency_ms")
        try:
            steps.append(
                Step(
                    float(duration),
                    float(raw["link_kbps"]),
                    None if loss is None else float(loss),
                    None if latency is None else int(latency),
                )
            )
        except TypeError as e:
            raise ValueError(f"step {i}: values must be numbers ({e})") from e
    return steps


def timeline(steps: Iterable[Step]) -> list[tuple[float, Step]]:
    """Steps in play order with their start offset in seconds."""
    out: list[tuple[float, Step]] = []
    t = 0.0
    for step in steps:
        out.append((t, step))
        t += step.duration_s
    return out


def http_base(relay_url: str) -> str:
    """`ws://host:8800/ws/peer` -> `http://host:8800` (`wss` -> `https`; http URLs are kept)."""
    base = relay_url.strip().rstrip("/")
    if base.endswith("/ws/peer"):
        base = base.removesuffix("/ws/peer")
    if base.startswith("wss://"):
        return "https://" + base.removeprefix("wss://")
    if base.startswith("ws://"):
        return "http://" + base.removeprefix("ws://")
    return base


def put_link(base: str, name: str, body: dict[str, Any]) -> dict[str, Any]:
    """`PUT {base}/api/links/{name}` with `body`; returns the updated link config."""
    req = urllib.request.Request(
        f"{base}/api/links/{urllib.parse.quote(name, safe='')}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
        return json.loads(resp.read())


def apply_step(
    base: str,
    links: Iterable[str],
    step: Step,
    put: Callable[[str, str, dict[str, Any]], dict[str, Any]] = put_link,
    *,
    attempts: int = PUT_ATTEMPTS,
    retry_wait_s: float = PUT_RETRY_WAIT_S,
    where: str = "",
) -> dict[str, dict[str, Any]]:
    """PUT the step on every link, `attempts` tries each; a link that keeps failing is warned
    about on stderr and left out of the result, and the other links are still set."""
    out: dict[str, dict[str, Any]] = {}
    for name in links:
        for attempt in range(1, attempts + 1):
            try:
                out[name] = put(base, name, step.body())
                break
            except (OSError, ValueError) as e:  # URLError, timeout, reset, bad JSON reply
                if attempt == attempts:
                    print(
                        f"    WARNING:{where} {name} not set to {json.dumps(step.body())} after"
                        f" {attempts} tries ({e}); it keeps its previous value",
                        file=sys.stderr,
                        flush=True,
                    )
                else:
                    time.sleep(retry_wait_s)
    return out


def describe(index: int, total: int, start_s: float, step: Step, links: Iterable[str]) -> str:
    extra = ""
    if step.loss_pct is not None:
        extra += f" loss {step.loss_pct:g}%"
    if step.latency_ms is not None:
        extra += f" latency {step.latency_ms} ms"
    return (
        f"[{index}/{total}] t={start_s:5.1f}s  {', '.join(links)} -> {step.link_kbps:g} kbps"
        f"{extra}  ({step.duration_s:g} s)"
    )


def _enter_listener() -> queue.Queue[bool]:
    """A queue that gets True for each line on stdin and False once stdin closes."""
    keys: queue.Queue[bool] = queue.Queue()

    def read() -> None:
        for _ in sys.stdin:
            keys.put(True)
        keys.put(False)

    threading.Thread(target=read, daemon=True).start()
    return keys


def wait_step(keys: queue.Queue[bool], duration_s: float, manual: bool) -> None:
    """Wait for Enter, or for `duration_s` unless `manual`; with stdin closed, the duration."""
    deadline = time.monotonic() + duration_s
    try:
        alive = keys.get(timeout=None if manual else duration_s)
    except queue.Empty:
        return
    if not alive:
        keys.put(False)  # keep the closed mark for the next steps
        time.sleep(max(0.0, deadline - time.monotonic()))


def run(
    steps: list[Step],
    links: list[str],
    base: str,
    *,
    dry_run: bool = False,
    manual: bool = False,
) -> None:
    plan = timeline(steps)
    pressed = None if dry_run else _enter_listener()
    # Each step ends `duration_s` after it began, retries included, so slow PUTs never shift
    # the rest of the timeline; after an early Enter the next step begins at that moment.
    step_start = time.monotonic()
    for i, (start, step) in enumerate(plan, 1):
        print(describe(i, len(plan), start, step, links), flush=True)
        if dry_run:
            for name in links:
                print(f"    PUT {base}/api/links/{name} {json.dumps(step.body())}")
            continue
        for name, cfg in apply_step(base, links, step, where=f" step {i}/{len(plan)}").items():
            print(f"    {name}: {json.dumps(cfg)}", flush=True)
        if i == len(plan) or pressed is None:
            continue
        if manual:
            print("    Enter: next step", flush=True)
        deadline = step_start + step.duration_s
        wait_step(pressed, max(0.0, deadline - time.monotonic()), manual)
        step_start = min(deadline, time.monotonic())


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    src = p.add_mutually_exclusive_group()
    src.add_argument(
        "--steps", help=f"seconds:kbps[:loss[:latency_ms]],... (default {DEFAULT_STEPS})"
    )
    src.add_argument("--schedule", type=Path, help="JSON schedule file")
    p.add_argument("--links", default=",".join(DEFAULT_LINKS), help="links (default %(default)s)")
    p.add_argument("--relay", default=None, help="relay URL (default: KADEM_RELAY_URL)")
    p.add_argument("--manual", action="store_true", help="each step lasts until Enter is pressed")
    p.add_argument("--dry-run", action="store_true", help="print the PUT calls, send nothing")
    args = p.parse_args(argv)

    try:
        if args.schedule:
            steps = steps_from_json(json.loads(args.schedule.read_text(encoding="utf-8")))
        else:
            steps = parse_steps(args.steps or DEFAULT_STEPS)
    except (ValueError, OSError) as e:
        p.error(str(e))
    links = [name.strip() for name in args.links.split(",") if name.strip()]
    if not links:
        p.error("no links given")
    base = http_base(args.relay or os.environ.get("KADEM_RELAY_URL", DEFAULT_RELAY_URL))
    try:
        run(steps, links, base, dry_run=args.dry_run, manual=args.manual)
    except KeyboardInterrupt:
        print("stopped", file=sys.stderr)
        return 130
    except OSError as e:
        print(f"relay {base} failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
