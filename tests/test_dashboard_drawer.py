"""The live dashboard drawer's demo-call buttons (`web/relay/dashboard-drawer.js`, #153, #172).

Which of "Aramayı başlat", "Kıyas (Kadem'siz)" and "Kapat" are locked. The drawer is plain
JavaScript, so `DRAWER.locks` runs in Node; these tests are skipped where Node is not installed.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

DRAWER_JS = Path(__file__).resolve().parents[1] / "web" / "relay" / "dashboard-drawer.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

# loads the drawer as the page does (one global DRAWER, KADEM stubbed) and prints locks() per case
HARNESS = """
const vm = require("vm"), fs = require("fs");
const [path, cases] = process.argv.slice(1);
const ctx = { KADEM: { params: new URLSearchParams("") } };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path, "utf8") + "\\n;globalThis.DRAWER = DRAWER;", ctx);
console.log(JSON.stringify(JSON.parse(cases).map(([demo, busy]) => ctx.DRAWER.locks(demo, busy))));
"""

OK = {"state": "ok", "detail": ""}
DOWN = {"state": "down", "detail": ""}


def status(state: str = "idle", *, pbx: dict = OK, others: dict = OK) -> dict:
    names = ("relay", "gateway_a", "gateway_b", "tunnel_a", "tunnel_b")
    checks = {name: others for name in names} | {"pbx": pbx}
    ready = state == "idle" and all(c["state"] == "ok" for c in checks.values())
    return {"ready": ready, "checks": checks, "call": {"state": state, "detail": ""}}


def locks(*cases: tuple[dict | None, str | None]) -> list[dict]:
    assert NODE is not None
    done = subprocess.run(
        [NODE, "-e", HARNESS, str(DRAWER_JS), json.dumps(cases)],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    return json.loads(done.stdout)


def test_all_up_and_idle_both_calls_open_hangup_locked() -> None:
    assert locks((status(), None)) == [{"call": False, "direct": False, "hangup": True}]


def test_direct_needs_only_the_pbx() -> None:
    no_kadem, pbx_down = status(others=DOWN), status(pbx=DOWN)
    assert locks((no_kadem, None), (pbx_down, None)) == [
        {"call": True, "direct": False, "hangup": True},
        {"call": True, "direct": True, "hangup": True},
    ]


def test_a_call_up_locks_both_calls_and_opens_hangup() -> None:
    assert (
        locks((status("dialing"), None), (status("active"), None))
        == [
            {"call": True, "direct": True, "hangup": False},
        ]
        * 2
    )


def test_any_request_in_flight_locks_every_button() -> None:
    cases = [(status(), "call"), (status(), "direct"), (status("active"), "hangup")]
    assert locks(*cases) == [{"call": True, "direct": True, "hangup": True}] * 3


def test_no_status_or_unknown_call_state_locks_the_calls() -> None:
    assert locks((None, None), (status("unknown"), None)) == [
        {"call": True, "direct": True, "hangup": True},
        {"call": True, "direct": True, "hangup": True},
    ]
