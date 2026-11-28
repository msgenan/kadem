import asyncio
import base64
import json
import threading
from dataclasses import dataclass
from typing import Any

import numpy as np
import pytest

from kadem.center.live import LiveHub
from kadem.center.state import CenterState, Report
from kadem.center.view import BusyNotice, caller_key, incidents, side_counters
from kadem.codecs import anlam

LAT, LON = 40.97901, 28.72553


@dataclass
class R:
    call_id: str
    kadem: bool
    link: str = "acik"
    live: bool = False
    tier: int = 3
    t_call_ms: int = 1_000
    t_first_info_ms: int | None = None
    lat: float | None = None
    lon: float | None = None
    people: int | None = None
    injured: int | None = None
    trapped: int | None = None
    hazards: int = 0
    text: str = ""
    label: str = ""
    reached: bool = True


def test_caller_key_strips_redial_counter() -> None:
    assert caller_key("lg-kapali-c01-3") == "lg-kapali-c01"
    assert caller_key("mac-1") == "mac"
    assert caller_key("c05") == "c05"
    assert caller_key("-1") == "-1"
    assert caller_key("lg-acik-c01-x") == "lg-acik-c01-x"


def test_side_counters_split_by_kadem_and_count_busy_callers() -> None:
    reports = [
        R("lg-kapali-c01-3", kadem=False, link="kapali", t_call_ms=10_000, t_first_info_ms=14_000),
        R("lg-acik-c01-1", kadem=True, t_call_ms=1_000, t_first_info_ms=1_400, live=False),
        R("mac-1", kadem=True, link="main", t_call_ms=2_000, t_first_info_ms=2_200, live=True),
        R("lg-acik-c02-1", kadem=True, reached=False),
    ]
    busy = [
        BusyNotice("lg-kapali-c01-1", "kapali", 0),  # c01 redialled twice, then got through
        BusyNotice("lg-kapali-c01-2", "kapali", 5_000),
        BusyNotice("lg-kapali-c02-1", "kapali", 1_000),  # c02 never got through
        BusyNotice("lg-kapali-c02-2", "kapali", 6_000),
        BusyNotice("x-1", "elsewhere", 0),  # unknown link, no report: not on either side
    ]
    s = side_counters(reports, busy)
    off, on = s["off"], s["on"]
    assert off["callers"] == 2 and off["calls"] == 1 and off["reached"] == 1
    assert off["busy"] == 1 and off["busy_signals"] == 4
    # first info is measured from the first dial (t=0), not from the accepted call (t=10 s)
    assert off["first_info_ms"] == [14_000] and off["first_info_median_ms"] == 14_000
    # the live stage call (mac-1) only shows as `live`, not as one of the callers
    assert on["callers"] == 2 and on["reached"] == 1 and on["busy"] == 0 and on["live"] == 1
    assert on["first_info_ms"] == [400] and on["first_info_median_ms"] == 400


def test_busy_side_falls_back_to_link_names_and_reports_on_the_link() -> None:
    s = side_counters([], [BusyNotice("a-1", "kapali", 0), BusyNotice("b-1", "acik", 0)])
    assert s["off"]["busy"] == 1 and s["on"]["busy"] == 1
    # a Kadem-on caller busy on tier 1 that then got tier 3 is not busy (other link: by its report)
    s = side_counters([R("b-2", kadem=True, link="x")], [BusyNotice("b-1", "x", 0)])
    assert s["on"]["busy"] == 0 and s["on"]["busy_signals"] == 0 and s["on"]["fallbacks"] == 1
    assert s["off"] == {**s["off"], "callers": 0, "busy": 0, "first_info_median_ms": None}


def test_incidents_merge_per_side_sorted_by_priority_with_parts() -> None:
    near = 0.0002  # ~20 m
    reports = [
        R("a-1", kadem=True, lat=LAT, lon=LON, trapped=1, text="Yelkovan Sokak 14 çöktü"),
        R("b-1", kadem=True, lat=LAT + near, lon=LON, injured=2, label="Arayan B", live=True),
        R("c-1", kadem=True, lat=LAT + 0.01, lon=LON, trapped=4, hazards=anlam.Hazard.GAS),
        R("d-1", kadem=True, lat=LAT + 0.02, lon=LON, reached=False),  # not reached: left out
        R("e-1", kadem=False, link="kapali", label="Arayan E"),  # Kadem off: no location
    ]
    out = incidents(reports)
    assert [i["side"] for i in out] == ["off", "on", "on"]
    off, top, second = out
    assert top["report_ids"] == ["c-1"] and top["id"] == "on-c-1"
    assert top["priority_parts"] == {
        "trapped": 120.0,
        "injured": 0.0,
        "hazards": 8.0,
        "reports": 6.0,
    }
    assert top["priority"] == 134.0
    assert second["report_ids"] == ["a-1", "b-1"] and second["reports"] == 2
    assert second["live"] and second["labels"] == ["Arayan B"]
    assert second["text"] == "Yelkovan Sokak 14 çöktü"
    assert off["lat"] is None and off["report_ids"] == ["e-1"] and off["id"] == "off-e-1"
    assert len({i["id"] for i in out}) == 3


def _incoming(call_id: str, kadem: bool, link: str, live: bool = False) -> dict[str, Any]:
    return {
        "type": "call_incoming",
        "call_id": call_id,
        "tier": 1,
        "kadem": kadem,
        "live": live,
        "caller": {"id": call_id, "label": "Canlı arayan"},
        "link": link,
        "t_ms": 1_000,
    }


def _frame(call_id: str, kind: str, payload: bytes, tier: int = 1) -> dict[str, Any]:
    return {
        "type": "frame",
        "call_id": call_id,
        "tier": tier,
        "kind": kind,
        "t_recv_ms": 1_200,
        "payload_b64": base64.b64encode(payload).decode(),
    }


INTRO = anlam.encode(
    anlam.AnlamFields(
        location=anlam.Location(lat_e5=4_097_901, lon_e5=2_872_553),
        counts=anlam.Counts(people=3, injured=1, trapped=2, hazards=anlam.Hazard(0)),
    )
)


def test_state_counts_busy_notices_and_snapshot_has_sides_and_incidents() -> None:
    s = CenterState()
    notice = {"type": "call_busy_notice", "link": "kapali", "t_ms": 500}
    s.handle({**notice, "call_id": "lg-kapali-c01-1", "reason": "no_capacity"}, now_ms=0)
    s.handle({**notice, "call_id": "lg-kapali-c02-1", "reason": "callee_offline"}, now_ms=0)
    s.handle(_incoming("lg-acik-c01-1", kadem=True, link="acik"), now_ms=0)
    s.handle(_frame("lg-acik-c01-1", "intro", INTRO), now_ms=0)
    snap = s.snapshot()
    assert snap["links"]["kapali"]["busy"] == 1  # a hard failure is not "line busy"
    assert snap["sides"]["off"]["busy"] == 1 and snap["sides"]["on"]["reached"] == 1
    assert [i["side"] for i in snap["incidents"]] == ["on"]
    assert snap["incidents"][0]["trapped"] == 2
    s.reset()
    assert s.snapshot()["sides"]["off"]["busy_signals"] == 0 and s.busy_notices == []


def test_live_sink_sees_only_live_calls() -> None:
    s = CenterState()
    seen: list[tuple[str, str, int]] = []
    s.live_sink = lambda report, kind, tier, payload: seen.append((report.call_id, kind, tier))
    s.handle(_incoming("mac-1", kadem=True, link="main", live=True), now_ms=0)
    s.handle(_incoming("lg-acik-c01-1", kadem=True, link="acik"), now_ms=0)
    s.handle(_frame("mac-1", "intro", INTRO), now_ms=0)
    s.handle(_frame("lg-acik-c01-1", "intro", INTRO), now_ms=0)
    assert seen == [("mac-1", "intro", 1)]

    def boom(*_: object) -> None:
        raise RuntimeError("view gone")

    s.live_sink = boom
    s.handle(_frame("mac-1", "intro", INTRO), now_ms=0)  # must not raise
    assert s.reports["mac-1"].reached


def _report() -> Report:
    return Report(
        call_id="mac-1", caller_id="mac", link="main", kadem=True, live=True, tier=1, t_call_ms=0
    )


TIER2 = bytes([4]) + b"\0" * 44  # one tier-2 payload (contents do not matter to fakes)


class _FakeMimi:
    """Stands in for `MimiDecoder`: tags its output and records the decoding thread."""

    def __init__(self, tag: bytes, threads: list[int]) -> None:
        self.tag, self.threads = tag, threads

    def decode_frame(self, payload: bytes) -> bytes:
        self.threads.append(threading.get_ident())
        return self.tag * 4


def _fake_hub(threads: list[int] | None = None) -> tuple[LiveHub, list[bytes]]:
    made: list[bytes] = []
    seen = threads if threads is not None else []

    def decoder(model: Any) -> _FakeMimi:
        assert model == "mimi"
        made.append(bytes([len(made) + 1]))
        return _FakeMimi(made[-1], seen)

    return LiveHub(load_mimi=lambda: "mimi", mimi_decoder=decoder), made


async def _next(hub: LiveHub) -> bytes | str:
    return await asyncio.wait_for(hub.next(), 2)


async def test_live_hub_text_and_tier2_unavailable_once() -> None:
    def broken() -> Any:
        raise ImportError("No module named 'moshi'")

    hub = LiveHub(load_mimi=broken)
    hub.warm_up()
    hub.sink(_report(), "intro", 1, INTRO)
    text = await _next(hub)
    assert isinstance(text, str)
    msg = json.loads(text)
    assert msg["type"] == "text" and msg["kind"] == "intro" and msg["trapped"] == 2
    assert msg["lat"] == pytest.approx(40.97901)
    await asyncio.sleep(0.05)  # let the failed load finish
    hub.sink(_report(), "audio", 2, TIER2)
    hub.sink(_report(), "audio", 2, TIER2)
    note = await _next(hub)
    assert isinstance(note, str)
    assert json.loads(note)["type"] == "audio_unavailable" and "moshi" in json.loads(note)["reason"]
    assert hub.queue.empty()


async def test_live_hub_decodes_tier1_opus_to_pcm() -> None:
    from kadem.codecs.opus import OpusEncoder

    enc = OpusEncoder()
    pcm_in = b"\0\1" * 480 * 3  # 60 ms of 24 kHz mono s16le
    packets = enc.encode_frames(pcm_in)
    assert packets
    hub = LiveHub()
    for payload in packets:
        hub.sink(_report(), "audio", 1, payload)
    out = b""
    while not hub.queue.empty():
        item = await _next(hub)
        assert isinstance(item, bytes)
        out += item
    assert len(out) % 2 == 0 and len(out) > 0


async def test_live_hub_decodes_tier2_in_a_worker_thread() -> None:
    threads: list[int] = []
    hub, made = _fake_hub(threads)
    hub.warm_up()
    await asyncio.sleep(0.05)
    hub.sink(_report(), "audio", 2, TIER2)
    hub.sink(_report(), "audio", 2, TIER2)
    assert await _next(hub) == b"\1" * 4
    assert await _next(hub) == b"\1" * 4
    assert made == [b"\1"]  # one decoder for the call while it stays on tier 2
    assert threads and threading.get_ident() not in threads


async def test_live_hub_tier_change_keeps_order_and_starts_a_fresh_mimi_stream() -> None:
    from kadem.codecs.opus import OpusEncoder

    hub, made = _fake_hub()
    hub.warm_up()
    await asyncio.sleep(0.05)
    opus = OpusEncoder().encode_frames(b"\0\1" * 480 * 3)
    hub.sink(_report(), "audio", 2, TIER2)
    hub.sink(_report(), "audio", 1, opus[0])
    hub.sink(_report(), "audio", 2, TIER2)
    first, middle, last = await _next(hub), await _next(hub), await _next(hub)
    assert first == b"\1" * 4 and last == b"\2" * 4  # back on tier 2: a new decoder
    assert isinstance(middle, bytes) and middle not in (first, last)
    assert made == [b"\1", b"\2"]


async def test_live_hub_skips_a_broken_tier2_frame_and_keeps_the_stream() -> None:
    from kadem.codecs.bitpack import unpack_codes

    class _Strict(_FakeMimi):
        def decode_frame(self, payload: bytes) -> bytes:
            unpack_codes(payload)  # raises on a broken payload, like the real decoder
            return super().decode_frame(payload)

    made: list[_Strict] = []

    def decoder(model: Any) -> _Strict:
        made.append(_Strict(b"\5", []))
        return made[-1]

    hub = LiveHub(load_mimi=lambda: "mimi", mimi_decoder=decoder)
    hub.warm_up()
    await asyncio.sleep(0.05)
    good = bytes([1]) + b"\0" * 11  # one Mimi frame: 8 x 11 bit = 11 bytes
    for broken in (b"", bytes([0]), bytes([4]) + b"\0" * 3):
        hub.sink(_report(), "audio", 2, broken)
    hub.sink(_report(), "audio", 2, good)
    assert await _next(hub) == b"\5" * 4  # broken frames are skipped, no note, no hang
    assert len(made) == 1 and hub.queue.empty()


async def test_live_hub_skips_tier2_audio_while_mimi_loads() -> None:
    gate = threading.Event()

    def slow() -> Any:
        gate.wait(2)
        return "mimi"

    hub = LiveHub(load_mimi=slow, mimi_decoder=lambda _: _FakeMimi(b"\7", []))
    hub.warm_up()
    hub.sink(_report(), "audio", 2, TIER2)
    hub.sink(_report(), "intro", 2, INTRO)
    text = await _next(hub)
    assert isinstance(text, str) and json.loads(text)["type"] == "text"  # no unavailable note
    gate.set()
    await asyncio.sleep(0.05)
    hub.sink(_report(), "audio", 2, TIER2)
    assert await _next(hub) == b"\7" * 4


async def test_live_hub_real_mimi_round_trip() -> None:
    pytest.importorskip("torch")
    pytest.importorskip("moshi")
    from huggingface_hub import hf_hub_download

    from kadem.codecs.neural import (
        MIMI_REPO,
        MIMI_WEIGHTS,
        PAYLOAD_BYTES_PCM,
        MimiEncoder,
        load_mimi,
    )

    try:
        hf_hub_download(MIMI_REPO, MIMI_WEIGHTS, local_files_only=True)
    except Exception:
        pytest.skip("Mimi weights not in the Hugging Face cache")
    t = np.arange(PAYLOAD_BYTES_PCM // 2) / 24_000
    pcm = (np.sin(2 * np.pi * 220 * t) * 8000).astype(np.int16).tobytes()
    payloads = MimiEncoder(model=load_mimi("cpu")).encode_frames(pcm)
    assert len(payloads) == 1
    hub = LiveHub(load_mimi=lambda: load_mimi("cpu"))
    hub.warm_up()
    assert hub._mimi is not None
    await asyncio.wait_for(hub._mimi, 120)
    hub.sink(_report(), "audio", 2, payloads[0])
    out = await asyncio.wait_for(hub.next(), 60)
    assert isinstance(out, bytes) and len(out) == PAYLOAD_BYTES_PCM


def test_link_decides_the_side_and_other_links_go_by_kadem() -> None:
    reports = [
        R("a-1", kadem=True, link="kapali", lat=LAT, lon=LON),  # link wins over the flag
        R("b-1", kadem=False, link="acik", lat=LAT + 0.01, lon=LON),
        R("mac-1", kadem=True, link="main", live=True, lat=LAT + 0.02, lon=LON),
    ]
    s = side_counters(reports, [BusyNotice("c-1", "acik", 0)])
    assert s["off"]["calls"] == 1 and s["on"]["calls"] == 1 and s["on"]["live"] == 1
    assert s["on"]["busy"] == 1 and s["off"]["busy"] == 0
    sides = {i["report_ids"][0]: i["side"] for i in incidents(reports)}
    assert sides == {"a-1": "off", "b-1": "on", "mac-1": "on"}


def test_kadem_on_step_downs_are_fallbacks_and_off_redials_stay_busy_signals() -> None:
    reports = [
        R("lg-acik-c01-3", kadem=True, link="acik"),
        R("lg-kapali-c01-2", kadem=False, link="kapali"),
    ]
    busy = [
        BusyNotice("lg-acik-c01-1", "acik", 0),  # tier 1 busy, then tier 2 busy, then tier 3
        BusyNotice("lg-acik-c01-2", "acik", 0),
        BusyNotice("lg-kapali-c01-1", "kapali", 0),  # heard busy, redialled, got through
        BusyNotice("mac-1", "main", 0),  # the live call's own step-down: not counted
    ]
    s = side_counters([*reports, R("mac-2", kadem=True, link="main", live=True)], busy)
    assert s["on"]["fallbacks"] == 2 and s["on"]["busy_signals"] == 0 and s["on"]["busy"] == 0
    assert s["off"]["busy_signals"] == 1 and s["off"]["fallbacks"] == 0 and s["off"]["busy"] == 0
    assert s["on"]["callers"] == 1


def test_incident_id_stays_when_a_late_report_reorders_incidents() -> None:
    a = R("a-1", kadem=True, lat=LAT, lon=LON, t_call_ms=1_000)
    b = R("b-1", kadem=True, lat=LAT + 0.01, lon=LON, t_call_ms=2_000)
    ids = {i["report_ids"][0]: i["id"] for i in incidents([a, b])}
    early = R(
        "z-1", kadem=True, lat=LAT + 0.02, lon=LON, t_call_ms=500
    )  # arrives late, dialled first
    ids2 = {i["report_ids"][0]: i["id"] for i in incidents([a, b, early])}
    assert ids2["a-1"] == ids["a-1"] == "on-a-1" and ids2["b-1"] == ids["b-1"]
