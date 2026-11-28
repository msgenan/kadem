"""The live dashboard's call model (`web/relay/dashboard-model.js`, #149).

Verdict, call clock and stream state. The model is plain JavaScript, so these tests run it in Node
(`dashboard_model_harness.js`); they are skipped where Node is not installed.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

MODEL_JS = Path(__file__).resolve().parents[1] / "web" / "relay" / "dashboard-model.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

HARNESS = Path(__file__).with_name("dashboard_model_harness.js")


def run(steps: list[dict]) -> list[dict]:
    assert NODE is not None
    done = subprocess.run(
        [NODE, str(HARNESS), str(MODEL_JS), json.dumps(steps)],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    return json.loads(done.stdout)


def live(ids: list[str], start: int, end: int, tier: int = 1) -> dict:
    return {"push": {"ids": ids, "from": start, "to": end, "tier": tier}}


def quiet(start: int, end: int) -> dict:
    return {"push": {"ids": [], "from": start, "to": end}}


def test_a_stream_gap_is_not_a_break_and_the_clock_holds_while_stale() -> None:
    # the panel's own stream is away from 5 s to 15 s; the call itself never left the relay's data
    during, after = run(
        [
            live(["c1"], 0, 5000),
            {"read": 12000},
            live(["c1"], 15000, 20000),
            {"read": 20000},
        ]
    )
    assert during == {**during, "stale": True, "callMs": 5000, "breaks": 0, "ended": False}
    assert after == {
        **after,
        "stale": False,
        "callMs": 20000,
        "breaks": 0,
        "ended": False,
        "epoch": 1,
    }


def test_hangup_stops_the_clock_and_a_new_call_starts_fresh() -> None:
    first, ended, second = run(
        [
            live(["c1"], 0, 5000, tier=1),
            live(["c1"], 5500, 8000, tier=2),  # a tier change, so the first call has events
            {"read": 8000},
            quiet(8500, 20000),
            {"read": 20000},
            live(["c2"], 20500, 25000),
            {"read": 25000},
        ]
    )
    assert first["events"] >= 1 and first["epoch"] == 1
    assert ended == {**ended, "ended": True, "callMs": 8000, "breaks": 0}
    assert second == {
        **second,
        "ended": False,
        "callMs": 4500,
        "breaks": 0,
        "epoch": 2,
        "events": 0,
    }


def test_the_same_call_back_after_the_relay_showed_none_is_one_break() -> None:
    [after] = run(
        [live(["c1"], 0, 5000), quiet(5500, 10000), live(["c1"], 10500, 12000), {"read": 12000}]
    )
    assert after == {**after, "breaks": 1, "callMs": 12000, "ended": False, "epoch": 1}


def test_a_short_quiet_spell_is_not_a_break() -> None:
    [after] = run(
        [live(["c1"], 0, 5000), quiet(5500, 7000), live(["c1"], 7500, 9000), {"read": 9000}]
    )
    assert after == {**after, "breaks": 0, "ended": False, "callMs": 9000}


def test_a_call_that_ended_while_the_stream_was_away_counts_no_break_when_it_returns() -> None:
    # stream away 5-15 s, then the relay shows no call (when it left is unknown), then the same call
    seen_gone, back = run(
        [
            live(["c1"], 0, 5000),
            quiet(15000, 16000),
            {"read": 16000},
            live(["c1"], 16500, 18000),
            {"read": 18000},
        ]
    )
    assert seen_gone == {**seen_gone, "ended": True, "callMs": 5000}
    assert back == {**back, "breaks": 0, "ended": False, "callMs": 18000}


def test_no_message_at_all_is_stale_after_three_seconds() -> None:
    early, late = run([{"read": 2000}, {"read": 4000}])
    assert early == {**early, "stale": False, "callMs": None}
    assert late == {**late, "stale": True, "callMs": None}
