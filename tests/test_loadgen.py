import asyncio
import json
from pathlib import Path

import numpy as np
import pytest
from websockets.asyncio.server import ServerConnection, serve

from kadem.codecs import anlam
from kadem.codecs.fields import extract_counts, extract_hazards
from kadem.loadgen import caller
from kadem.loadgen.__main__ import parse_args, run
from kadem.loadgen.caller import (
    CallerSpec,
    CallResult,
    DialPlan,
    intro_packet,
    load_scenario,
    pad_pcm,
    peer_name,
    summarize,
    tier_order,
    utterance_packet,
)

SCENARIO = Path(__file__).resolve().parents[1] / "data" / "scenario" / "callers.json"

SPEC = CallerSpec(
    id="c01",
    label="Arayan 01",
    lat=40.979184,
    lon=28.725604,
    text="Yelkovan Sokak 14, 8 kişi içeride kaldı, gaz kokusu da var.",
    audio="recordings/scenario/c01.wav",
)


def test_scenario_loads_40_callers() -> None:
    callers = load_scenario(SCENARIO)
    assert len(callers) == 40
    assert len({c.id for c in callers}) == 40


def test_peer_names_differ_per_link() -> None:
    assert peer_name("kapali", "c01") != peer_name("acik", "c01")


def test_tier_order() -> None:
    assert tier_order(kadem=False) == (1,)
    assert tier_order(kadem=False, mimi=False) == (1,)
    assert tier_order(kadem=True) == (1, 2, 3)
    assert tier_order(kadem=True, mimi=False) == (1, 3)


def test_kadem_off_redials_every_5s_at_most_6_tries() -> None:
    plan = DialPlan(tier_order(False))
    waits = []
    while (w := plan.on_busy()) is not None:
        assert plan.tier == 1
        waits.append(w)
    assert waits == [5.0] * 5
    assert plan.tries == 6
    assert plan.busy == 6
    assert plan.busy_tries == 6


def test_kadem_on_steps_down_then_redials() -> None:
    plan = DialPlan(tier_order(True))
    assert plan.tier == 1
    assert plan.on_busy() == 0.0
    assert plan.tier == 2
    assert plan.on_busy() == 0.0
    assert plan.tier == 3
    assert plan.on_busy() == 5.0  # even tier 3 busy (callee offline): redial from tier 1
    assert plan.tier == 1
    assert (plan.tries, plan.busy, plan.busy_tries) == (2, 3, 1)


def test_dial_plan_rejects_empty_order() -> None:
    with pytest.raises(ValueError):
        DialPlan(())


def test_intro_packet_has_location_and_counts_only() -> None:
    f = anlam.decode(intro_packet(SPEC))
    assert f.location == anlam.Location(4_097_918, 2_872_560)
    assert f.counts is not None
    assert f.counts.people == extract_counts(SPEC.text).people
    assert f.counts.hazards & extract_hazards(SPEC.text) == extract_hazards(SPEC.text)
    assert f.counts.hazards & anlam.Hazard.GAS
    assert f.text is None and f.prosody is None


def test_utterance_packet_carries_text_and_counts() -> None:
    f = anlam.decode(utterance_packet(SPEC))
    assert f.text == SPEC.text
    assert f.location is not None
    assert f.counts == anlam.decode(intro_packet(SPEC)).counts
    assert f.prosody is None


def test_utterance_packet_with_audio_has_prosody() -> None:
    t = np.arange(24_000 * 2) / 24_000
    audio = (0.3 * np.sin(2 * np.pi * 180 * t)).astype(np.float32)
    f = anlam.decode(utterance_packet(SPEC, audio))
    assert f.prosody is not None
    assert len(f.prosody.emphasis) == len(SPEC.text.split())


def test_pad_pcm() -> None:
    assert pad_pcm(b"", 4) == b""
    assert pad_pcm(b"\x01\x02", 4) == b"\x01\x02\x00\x00"
    assert pad_pcm(b"abcd", 4) == b"abcd"


def test_summary_counts() -> None:
    results = [
        CallResult("c01", tier=1, busy=0),
        CallResult("c02", tier=None, busy=6, busy_tries=6, tries=6),
        CallResult("c03", tier=3, busy=2),
        CallResult("c04", error="cannot reach relay"),
    ]
    text = summarize("kapali", False, results)
    assert "link=kapali" in text
    assert "Kadem=kapalı" in text
    assert "arayan=4" in text
    assert "ulaşan=2" in text
    assert "toplam busy=8" in text
    assert "vazgeçen=1" in text
    assert "hata=1" in text


async def _dial(
    argv: list[str], monkeypatch: pytest.MonkeyPatch
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Run the CLI against a fake relay; return the hellos and call_requests it sent."""
    monkeypatch.setattr(caller, "ACK_TIMEOUT_S", 0.2)  # no audio files in CI: nothing to ack
    hellos: list[dict[str, object]] = []
    requests: list[dict[str, object]] = []

    async def handler(ws: ServerConnection) -> None:
        hello = json.loads(await ws.recv())
        hellos.append(hello)
        await ws.send(json.dumps({**hello, "type": "welcome"}))
        async for raw in ws:
            msg = json.loads(raw)
            if msg["type"] == "call_request":
                requests.append(msg)
                await ws.send(
                    json.dumps({"type": "call_accepted", "call_id": msg["call_id"], "tier": 1})
                )
            elif msg["type"] == "frame":
                ack = {"type": "ack", "call_id": msg["call_id"], "seq": msg["seq"]}
                await ws.send(json.dumps({**ack, "delivered": True, "t_deliver_ms": 0}))

    async with serve(handler, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        args = parse_args(
            [
                *argv,
                "--relay",
                f"ws://127.0.0.1:{port}",
                "--count",
                "3",
                "--stagger-ms",
                "0",
                "--hold-s",
                "0",
            ]
        )
        await asyncio.wait_for(run(args), 30)
    return hellos, requests


async def test_to_gateway_sends_live_false_calls_on_the_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hellos, requests = await _dial(["--to", "gw-b", "--link", "a-b", "--kadem", "off"], monkeypatch)
    assert len(requests) == 3
    assert {h["link"] for h in hellos} == {"a-b"}
    for r in requests:
        assert r["to"] == "gw-b"
        assert r["live"] is False
        assert r["tier"] == 1 and r["kadem"] is False
        assert "pair" not in r and "dial" not in r  # no pair: gateway B counts and sinks it


async def test_default_target_is_still_112(monkeypatch: pytest.MonkeyPatch) -> None:
    assert parse_args(["--link", "kapali", "--kadem", "off"]).to == "112"
    hellos, requests = await _dial(["--link", "kapali", "--kadem", "off"], monkeypatch)
    assert {h["link"] for h in hellos} == {"kapali"}
    assert [r["to"] for r in requests] == ["112"] * 3
    assert all(r["live"] is False for r in requests)
