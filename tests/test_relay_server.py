import base64
import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from kadem.relay.server import DASHBOARD_ASSETS, WEB_DIR, Call, Relay, create_app


@pytest.fixture
def client() -> Iterator[TestClient]:
    # One TestClient context = one event loop shared by every websocket below.
    with TestClient(create_app()) as c:
        c.put("/api/links/main", json={"latency_ms": 0})
        yield c


def hello(ws: WebSocketTestSession, peer: str, link: str = "main") -> None:
    ws.send_json({"type": "hello", "peer": peer, "link": link})
    assert ws.receive_json() == {"type": "welcome", "peer": peer, "link": link}


def call_request(call_id: str, tier: int = 1) -> dict[str, Any]:
    return {
        "type": "call_request",
        "call_id": call_id,
        "to": "112",
        "tier": tier,
        "kadem": True,
        "live": True,
        "caller": {"id": "mac", "label": "Canlı arayan"},
    }


def frame(call_id: str, seq: int, payload: bytes = b"x" * 45) -> dict[str, Any]:
    return {
        "type": "frame",
        "call_id": call_id,
        "seq": seq,
        "tier": 1,
        "kind": "audio",
        "t_send_ms": 0,
        "payload_b64": base64.b64encode(payload).decode(),
    }


def test_call_frames_and_acks(client: TestClient) -> None:
    with (
        client.websocket_connect("/ws/peer") as center,
        client.websocket_connect("/ws/peer") as mac,
    ):
        hello(center, "112")
        hello(mac, "mac")

        mac.send_json(call_request("mac-1"))
        assert mac.receive_json() == {"type": "call_accepted", "call_id": "mac-1", "tier": 1}
        incoming = center.receive_json()
        assert incoming["type"] == "call_incoming"
        assert incoming["call_id"] == "mac-1" and incoming["live"] is True
        assert incoming["caller"] == {"id": "mac", "label": "Canlı arayan"}
        assert incoming["link"] == "main"
        assert isinstance(incoming["t_ms"], int)

        mac.send_json(frame("mac-1", 17))
        got = center.receive_json()
        assert got["seq"] == 17 and got["payload_b64"] == frame("mac-1", 17)["payload_b64"]
        assert isinstance(got["t_recv_ms"], int)
        ack = mac.receive_json()
        assert ack["type"] == "ack" and ack["seq"] == 17 and ack["delivered"] is True
        assert ack["t_deliver_ms"] == got["t_recv_ms"]

        mac.send_json({"type": "tier_change", "call_id": "mac-1", "tier": 2})
        assert mac.receive_json() == {"type": "tier_accepted", "call_id": "mac-1", "tier": 2}
        assert center.receive_json() == {"type": "tier_changed", "call_id": "mac-1", "tier": 2}

        stats = client.get("/api/stats").json()
        call = stats["links"]["main"]["calls"]["mac-1"]
        assert call["tier"] == 2 and call["bytes_sent"] == 45 and call["delivered"] == 1
        assert stats["links"]["main"]["reserved_kbps"] == 1.1

        mac.send_json({"type": "hangup", "call_id": "mac-1"})
        assert center.receive_json() == {"type": "hangup", "call_id": "mac-1"}
        assert client.get("/api/stats").json()["links"]["main"]["calls"] == {}


def test_busy_when_link_is_full(client: TestClient) -> None:
    client.put("/api/links/main", json={"link_kbps": 6})  # 90 % = 5.4 kbps < 6
    with (
        client.websocket_connect("/ws/peer") as center,
        client.websocket_connect("/ws/peer") as mac,
    ):
        hello(center, "112")
        hello(mac, "mac")
        mac.send_json(call_request("mac-1", tier=1))
        assert mac.receive_json() == {
            "type": "call_busy",
            "call_id": "mac-1",
            "tier": 1,
            "reason": "no_capacity",
        }
        notice = center.receive_json()
        assert isinstance(notice.pop("t_ms"), int)
        assert notice == {
            "type": "call_busy_notice",
            "call_id": "mac-1",
            "link": "main",
            "reason": "no_capacity",
        }
        mac.send_json(call_request("mac-2", tier=2))
        assert mac.receive_json()["type"] == "call_accepted"
        assert center.receive_json()["call_id"] == "mac-2"
        mac.send_json({"type": "tier_change", "call_id": "mac-2", "tier": 1})
        assert mac.receive_json()["type"] == "tier_busy"


def test_lost_frame_acks_not_delivered(client: TestClient) -> None:
    client.put("/api/links/main", json={"loss_pct": 100})
    with (
        client.websocket_connect("/ws/peer") as center,
        client.websocket_connect("/ws/peer") as mac,
    ):
        hello(center, "112")
        hello(mac, "mac")
        mac.send_json(call_request("mac-1"))
        mac.receive_json()
        center.receive_json()
        mac.send_json(frame("mac-1", 1))
        ack = mac.receive_json()
        assert ack["type"] == "ack" and ack["delivered"] is False
        call = client.get("/api/stats").json()["links"]["main"]["calls"]["mac-1"]
        assert call["dropped"] == 1 and call["delivered"] == 0


def test_callee_offline_and_duplicate_peer(client: TestClient) -> None:
    with client.websocket_connect("/ws/peer") as mac:
        hello(mac, "mac")
        mac.send_json(call_request("mac-1"))
        assert mac.receive_json()["reason"] == "callee_offline"
        with client.websocket_connect("/ws/peer") as dup:
            dup.send_json({"type": "hello", "peer": "mac", "link": "main"})
            with pytest.raises(WebSocketDisconnect):
                dup.receive_json()


def test_disconnect_hangs_up_calls(client: TestClient) -> None:
    with client.websocket_connect("/ws/peer") as center:
        hello(center, "112")
        with client.websocket_connect("/ws/peer") as mac:
            hello(mac, "mac")
            mac.send_json(call_request("mac-1"))
            mac.receive_json()
            center.receive_json()
        assert center.receive_json() == {"type": "hangup", "call_id": "mac-1"}
        assert client.get("/api/stats").json()["links"]["main"]["reserved_kbps"] == 0


def test_links_api_and_monitor(client: TestClient) -> None:
    links = client.get("/api/links").json()
    assert links["main"] == {
        "link_kbps": 64,
        "latency_ms": 0,
        "loss_pct": 0,
        "queue_ms_max": 1500,
        "overhead_bytes": 0,
    }
    r = client.put("/api/links/kapali", json={"link_kbps": 12, "loss_pct": 5})
    assert r.status_code == 200 and r.json()["link_kbps"] == 12 and r.json()["latency_ms"] == 20
    assert set(client.get("/api/links").json()) == {"main", "kapali"}
    assert client.put("/api/links/main", json={"link_kbps": 0}).status_code == 422
    assert client.put("/api/links/main", json={"bogus": 1}).status_code == 422

    with client.websocket_connect("/ws/monitor") as mon:
        stats = mon.receive_json()
        assert stats["links"]["kapali"]["link_kbps"] == 12
        assert "queued_bytes" in stats["links"]["main"]


def test_control_page_is_served(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200 and "/ws/monitor" in r.text


def test_bad_messages_keep_the_call_up(client: TestClient) -> None:
    with (
        client.websocket_connect("/ws/peer") as center,
        client.websocket_connect("/ws/peer") as mac,
    ):
        hello(center, "112")
        hello(mac, "mac")
        mac.send_json(call_request("mac-1"))
        mac.receive_json()
        center.receive_json()
        mac.send_text("[1, 2]")  # valid JSON, not an object
        mac.send_text("not json")
        mac.send_bytes(b"\x00\x01")
        mac.send_json({"type": "call_request", "call_id": "mac-2"})  # missing fields
        mac.send_json(frame("mac-1", 1))
        assert center.receive_json()["seq"] == 1
        assert mac.receive_json()["type"] == "ack"


def test_bad_hello_is_closed(client: TestClient) -> None:
    for first in ("[]", "not json", b"\x00"):
        with client.websocket_connect("/ws/peer") as ws:
            if isinstance(first, bytes):
                ws.send_bytes(first)
            else:
                ws.send_text(first)
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 1008


def test_callee_frames_and_hangup_reach_caller(client: TestClient) -> None:
    client.put("/api/links/main", json={"latency_ms": 50})
    with (
        client.websocket_connect("/ws/peer") as center,
        client.websocket_connect("/ws/peer") as mac,
    ):
        hello(center, "112")
        hello(mac, "mac")
        mac.send_json(call_request("mac-1"))
        mac.receive_json()
        before = center.receive_json()["t_ms"]
        center.send_json(frame("mac-1", 5))
        got = mac.receive_json()
        assert got["seq"] == 5 and got["t_recv_ms"] - before >= 50
        assert center.receive_json()["type"] == "ack"
        center.send_json({"type": "tier_change", "call_id": "mac-1", "tier": 2})
        assert center.receive_json()["reason"] == "no_call"  # only the caller changes tier
        center.send_json({"type": "hangup", "call_id": "mac-1"})
        assert mac.receive_json() == {"type": "hangup", "call_id": "mac-1"}


def test_busy_notice_carries_the_caller_link(client: TestClient) -> None:
    client.put("/api/links/kapali", json={"link_kbps": 6, "latency_ms": 0})
    with (
        client.websocket_connect("/ws/peer") as center,
        client.websocket_connect("/ws/peer") as synth,
    ):
        hello(center, "112")
        hello(synth, "s1", link="kapali")
        synth.send_json(call_request("s1-1"))
        assert synth.receive_json()["reason"] == "no_capacity"
        notice = center.receive_json()
        assert notice["type"] == "call_busy_notice" and notice["link"] == "kapali"
        synth.send_json(call_request("s1-2", tier=2))
        assert synth.receive_json()["type"] == "call_accepted"
        incoming = center.receive_json()
        assert incoming["type"] == "call_incoming" and incoming["link"] == "kapali"


def test_busy_notice_only_reaches_a_connected_callee(client: TestClient) -> None:
    with (
        client.websocket_connect("/ws/peer") as center,
        client.websocket_connect("/ws/peer") as mac,
    ):
        hello(center, "112")
        hello(mac, "mac")
        mac.send_json({**call_request("mac-1"), "to": "999"})  # offline callee: no notice
        assert mac.receive_json()["reason"] == "callee_offline"
        mac.send_json({**call_request("mac-2"), "to": "mac"})  # calling yourself: no notice
        assert mac.receive_json()["reason"] == "callee_offline"
        mac.send_json(call_request("mac-3", tier=9))  # hard failures still notify, same reason
        assert mac.receive_json()["reason"] == "bad_tier"
        notice = center.receive_json()  # the first message the center sees is this one
        assert notice["type"] == "call_busy_notice" and notice["call_id"] == "mac-3"
        assert notice["reason"] == "bad_tier"


def test_dashboard_is_served(client: TestClient) -> None:
    page = client.get("/dashboard")
    assert page.status_code == 200
    assert "Kadem · canlı ölçüm" in page.text
    for name in DASHBOARD_ASSETS:
        assert client.get(f"/dashboard/{name}").status_code == 200, name
    assert client.get("/dashboard/dashboard-terraces.webp").headers["content-type"] == "image/webp"
    assert client.get("/dashboard/dashboard-tier-1.svg").headers["content-type"] == "image/svg+xml"
    assert client.get("/dashboard/server.py").status_code == 404
    assert client.get("/dashboard/index.html").status_code == 404


def test_dashboard_references_only_served_files() -> None:
    """Every /dashboard/<name> the page, its styles and scripts ask for is on the list, and
    nothing on the list is a large file: the page runs offline from the repo (#149)."""
    asked: set[str] = set()
    for name in ("dashboard.html", *DASHBOARD_ASSETS):
        if name.endswith((".html", ".css", ".js")):
            text = (WEB_DIR / name).read_text("utf-8")
            asked |= set(re.findall(r"/dashboard/([\w.-]+?)(?=[\"'`)])", text))
    asked |= {f"dashboard-tier-{t}.svg" for t in (1, 2, 3)}  # dashboard.js builds these names
    assert asked <= set(DASHBOARD_ASSETS)
    for name in DASHBOARD_ASSETS:
        assert (WEB_DIR / name).stat().st_size < 300_000, name


# --- contract v2: window, fits, peers and the metrics message (4.4, 4.5) ------------------------


def sync(ws: WebSocketTestSession) -> None:
    """Round-trip one message so everything sent before it has been handled by the relay."""
    ws.send_json({"type": "tier_change", "call_id": "nope", "tier": 1})
    assert ws.receive_json()["type"] == "tier_busy"


def metrics(call_id: str, **extra: Any) -> dict[str, Any]:
    leg = {"call_id": call_id, "pair": "p1", "dir": "a-b", "role": "tx", "tier": 1, **extra}
    return {"type": "metrics", "t_ms": 1, "legs": [leg]}


def test_metrics_are_kept_per_peer_and_dropped_on_disconnect(client: TestClient) -> None:
    with client.websocket_connect("/ws/peer") as gw_b:
        hello(gw_b, "gw-b", "b-a")
        assert client.get("/api/stats").json()["peers"] == {}
        with client.websocket_connect("/ws/peer") as gw_a:
            hello(gw_a, "gw-a", "a-b")
            gw_a.send_json(metrics("a-1", verdict="good"))
            gw_a.send_json(metrics("a-1", verdict="bad", future_key=[1, 2]))  # last one wins
            gw_a.send_json({"type": "metrics", "legs": "not a list"})  # ignored
            gw_a.send_json({"type": "metrics"})  # ignored
            sync(gw_a)
            peers = client.get("/api/stats").json()["peers"]
            assert set(peers) == {"gw-a"}
            assert peers["gw-a"]["legs"][0]["verdict"] == "bad"
            assert peers["gw-a"]["legs"][0]["future_key"] == [1, 2]
            with client.websocket_connect("/ws/monitor") as mon:
                assert mon.receive_json()["peers"]["gw-a"]["legs"][0]["call_id"] == "a-1"
            # Metrics are never forwarded and use no link capacity.
            stats = client.get("/api/stats").json()
            assert stats["links"]["a-b"]["window"]["frames"] == 0
        sync(gw_b)  # gw-b got nothing from gw-a's metrics
        assert client.get("/api/stats").json()["peers"] == {}


def test_stats_carry_window_and_fits(client: TestClient) -> None:
    with (
        client.websocket_connect("/ws/peer") as center,
        client.websocket_connect("/ws/peer") as mac,
    ):
        hello(center, "112")
        hello(mac, "mac")
        mac.send_json(call_request("mac-1"))
        mac.receive_json()
        center.receive_json()
        for seq in range(3):
            mac.send_json(frame("mac-1", seq))
            center.receive_json()
            mac.receive_json()
        link = client.get("/api/stats").json()["links"]["main"]
        window = link["window"]
        assert window["frames"] == 3 and window["delivered"] == 3 and window["dropped"] == 0
        assert window["payload_bytes_last"] == 45 and set(window["by_tier"]) == {"1"}
        assert window["tx_kbps"] == pytest.approx(3 * 45 * 8 / window["window_ms"])
        assert link["fits"]["1"] == 9 and link["fits"]["g711"] == 1
        assert link["fits"]["tier3_kbps"] == 0.11


def test_fits_uses_the_measured_tier3_rate() -> None:
    now = [1_000_000]
    with TestClient(create_app(Relay(clock=lambda: now[0]))) as client:
        client.put("/api/links/main", json={"latency_ms": 0})
        with (
            client.websocket_connect("/ws/peer") as center,
            client.websocket_connect("/ws/peer") as mac,
        ):
            hello(center, "112")
            hello(mac, "mac")
            mac.send_json(call_request("mac-3", tier=3))
            mac.receive_json()
            center.receive_json()
            mac.send_json({**frame("mac-3", 0, b"x" * 150), "tier": 3})
            center.receive_json()
            mac.receive_json()
            now[0] += 10_000  # 150 bytes over 10 s of tier 3 = 0.12 kbps
            fits = client.get("/api/stats").json()["links"]["main"]["fits"]
            assert fits["tier3_kbps"] == pytest.approx(0.12)
            assert fits["3"] == 533  # 64 / 0.12
            mac.send_json({"type": "tier_change", "call_id": "mac-3", "tier": 1})
            mac.receive_json()
            center.receive_json()
            fits = client.get("/api/stats").json()["links"]["main"]["fits"]
            assert fits["tier3_kbps"] == 0.11  # no tier-3 calls left: default


def test_tier3_time_adds_up_over_several_tier3_spells() -> None:
    call = Call("c-1", "mac", "112", "main", 1, {})
    call.set_tier(1, 0)
    call.set_tier(3, 1_000)  # 3 s at tier 3
    call.set_tier(1, 4_000)  # 2 s at tier 1, not counted
    call.set_tier(3, 6_000)  # still at tier 3 since 6 s
    assert call.tier3_sample(9_500) == (0, 6_500)
    call.set_tier(3, 9_500)  # re-asking for tier 3 neither loses nor double-counts time
    assert call.tier3_sample(10_000) == (0, 7_000)


def test_step_down_drops_the_old_tiers_queued_audio_but_not_text() -> None:
    now = [1_000_000]
    with TestClient(create_app(Relay(clock=lambda: now[0]))) as client:
        client.put("/api/links/main", json={"latency_ms": 0})
        with (
            client.websocket_connect("/ws/peer") as center,
            client.websocket_connect("/ws/peer") as mac,
        ):
            hello(center, "112")
            hello(mac, "mac")
            mac.send_json(call_request("mac-1"))
            mac.receive_json()
            center.receive_json()
            client.put("/api/links/main", json={"link_kbps": 3})  # the link narrows: 45 B = 120 ms
            for seq in (1, 2, 3):
                mac.send_json(frame("mac-1", seq))
            text = {**frame("mac-1", 4, b"t" * 15), "kind": "utterance"}  # 40 ms
            mac.send_json(text)
            sync(mac)
            now[0] += 10  # frame 1 is on the wire, 2 and 3 wait, the text waits behind them
            mac.send_json({"type": "tier_change", "call_id": "mac-1", "tier": 2})
            assert mac.receive_json()["type"] == "tier_accepted"
            assert center.receive_json()["type"] == "tier_changed"
            for seq in (2, 3):
                ack = mac.receive_json()
                assert ack["seq"] == seq and ack["delivered"] is False
                assert ack["t_deliver_ms"] == now[0]
            mac.send_json({**frame("mac-1", 5), "tier": 2})
            got = [center.receive_json() for _ in range(3)]
            assert [(m["seq"], m["kind"]) for m in got] == [
                (1, "audio"),
                (4, "utterance"),
                (5, "audio"),
            ]
            assert got[1]["t_recv_ms"] == 1_000_160  # was 1_000_400 behind frames 2 and 3
            assert got[2]["t_recv_ms"] == 1_000_280
            acks = [mac.receive_json() for _ in range(3)]
            assert [(a["seq"], a["delivered"]) for a in acks] == [(1, True), (4, True), (5, True)]
            stats = client.get("/api/stats").json()["links"]["main"]
            call = stats["calls"]["mac-1"]
            assert (call["delivered"], call["dropped"], call["dropped_stale"]) == (3, 0, 2)
            assert stats["window"]["dropped_stale"] == 2 and stats["window"]["dropped"] == 0
            assert stats["window"]["loss_pct"] == 0.0
            assert stats["window"]["by_tier"]["1"]["dropped_stale"] == 2


def test_step_up_keeps_the_queue() -> None:
    now = [1_000_000]
    with TestClient(create_app(Relay(clock=lambda: now[0]))) as client:
        client.put("/api/links/main", json={"latency_ms": 0, "link_kbps": 10})
        with (
            client.websocket_connect("/ws/peer") as center,
            client.websocket_connect("/ws/peer") as mac,
        ):
            hello(center, "112")
            hello(mac, "mac")
            mac.send_json(call_request("mac-1", tier=2))
            mac.receive_json()
            center.receive_json()
            for seq in (1, 2):
                mac.send_json({**frame("mac-1", seq), "tier": 2})
            sync(mac)
            mac.send_json({"type": "tier_change", "call_id": "mac-1", "tier": 1})
            assert mac.receive_json()["type"] == "tier_accepted"
            assert center.receive_json()["type"] == "tier_changed"
            assert [center.receive_json()["seq"] for _ in range(2)] == [1, 2]
            assert [mac.receive_json()["delivered"] for _ in range(2)] == [True, True]
            call = client.get("/api/stats").json()["links"]["main"]["calls"]["mac-1"]
            assert call["dropped_stale"] == 0 and call["delivered"] == 2


def test_step_down_drops_only_that_calls_audio_and_moves_other_calls_forward() -> None:
    now = [1_000_000]
    with TestClient(create_app(Relay(clock=lambda: now[0]))) as client:
        client.put("/api/links/main", json={"latency_ms": 0})
        with (
            client.websocket_connect("/ws/peer") as center,
            client.websocket_connect("/ws/peer") as mac,
            client.websocket_connect("/ws/peer") as pc,
        ):
            hello(center, "112")
            hello(mac, "mac")
            hello(pc, "pc")
            mac.send_json(call_request("mac-1"))
            pc.send_json(call_request("pc-1", tier=3) | {"caller": {"id": "pc", "label": "PC"}})
            for ws in (mac, pc, center, center):
                ws.receive_json()
            client.put("/api/links/main", json={"link_kbps": 3})  # 45 B = 120 ms
            for seq in (1, 2):  # queue: mac 1, pc 1, mac 2, pc 2
                for ws, call_id in ((mac, "mac-1"), (pc, "pc-1")):
                    ws.send_json(frame(call_id, seq))
                    sync(ws)
            now[0] += 10  # 1 -> 3: tier 3 reserves nothing, so it fits next to pc's call
            mac.send_json({"type": "tier_change", "call_id": "mac-1", "tier": 3})
            assert mac.receive_json()["type"] == "tier_accepted"
            assert center.receive_json()["type"] == "tier_changed"
            ack = mac.receive_json()
            assert (ack["seq"], ack["delivered"]) == (2, False)
            got = [center.receive_json() for _ in range(3)]
            assert [(m["call_id"], m["seq"], m["t_recv_ms"]) for m in got] == [
                ("mac-1", 1, 1_000_120),
                ("pc-1", 1, 1_000_240),  # was ahead of the dropped frame: unchanged
                ("pc-1", 2, 1_000_360),  # was 1_000_480 behind mac's frame 2
            ]
            assert [pc.receive_json()["delivered"] for _ in range(2)] == [True, True]
            calls = client.get("/api/stats").json()["links"]["main"]["calls"]
            assert calls["mac-1"]["dropped_stale"] == 1 and calls["mac-1"]["dropped"] == 0
            assert calls["pc-1"]["dropped_stale"] == 0 and calls["pc-1"]["delivered"] == 2
