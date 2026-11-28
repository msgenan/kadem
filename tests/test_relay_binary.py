"""Relay binary frames (contract 4.1-4.3, #105): legs, mixed JSON and binary calls, accounting."""

import base64
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession

from kadem.edge import relay_client as rc
from kadem.gateway import frames
from kadem.relay.server import Relay, create_app

PAYLOAD = bytes(range(46))


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as c:
        for name in ("main", "a-b", "b-a"):
            c.put(f"/api/links/{name}", json={"latency_ms": 0})
        yield c


def hello(ws: WebSocketTestSession, peer: str, link: str, binary: bool = False) -> None:
    msg: dict[str, Any] = {"type": "hello", "peer": peer, "link": link}
    if binary:
        msg["binary"] = True
    ws.send_json(msg)
    assert ws.receive_json() == msg | {"type": "welcome"}


def dial(ws: WebSocketTestSession, call_id: str, to: str) -> dict[str, Any]:
    ws.send_json(rc.call_request(call_id, 1, True, True, "**42", "Telefon", to=to))
    accepted = ws.receive_json()
    assert accepted["type"] == "call_accepted"
    return accepted


def test_hello_binary_is_echoed_only_when_asked(client: TestClient) -> None:
    with (
        client.websocket_connect("/ws/peer") as plain,
        client.websocket_connect("/ws/peer") as gw,
    ):
        plain.send_json({"type": "hello", "peer": "112", "link": "main"})
        assert plain.receive_json() == {"type": "welcome", "peer": "112", "link": "main"}
        gw.send_json({"type": "hello", "peer": "gw-a", "link": "a-b", "binary": True})
        welcome = gw.receive_json()
        assert welcome == {"type": "welcome", "peer": "gw-a", "link": "a-b", "binary": True}


def test_binary_call_between_two_gateways(client: TestClient) -> None:
    with (
        client.websocket_connect("/ws/peer") as gw_a,
        client.websocket_connect("/ws/peer") as gw_b,
    ):
        hello(gw_a, "gw-a", "a-b", binary=True)
        hello(gw_b, "gw-b", "b-a", binary=True)
        leg = dial(gw_a, "p-a-b", "gw-b")["leg"]
        incoming = gw_b.receive_json()
        assert incoming["type"] == "call_incoming" and incoming["leg"] == leg

        t_ms = rc.epoch_ms()
        data = frames.encode(leg, 17, 1, "audio", t_ms, PAYLOAD)
        gw_a.send_bytes(data)
        assert gw_b.receive_bytes() == data  # forwarded unchanged
        ack = gw_a.receive_json()
        assert ack == {
            "type": "ack",
            "call_id": "p-a-b",
            "seq": 17,
            "delivered": True,
            "t_deliver_ms": ack["t_deliver_ms"],
        }
        call = client.get("/api/stats").json()["links"]["a-b"]["calls"]["p-a-b"]
        assert call["bytes_sent"] == len(PAYLOAD)  # payload only, header not counted
        assert call["delivered"] == 1


def test_seq_wraps_and_acks_carry_the_full_seq(client: TestClient) -> None:
    with (
        client.websocket_connect("/ws/peer") as gw_a,
        client.websocket_connect("/ws/peer") as gw_b,
    ):
        hello(gw_a, "gw-a", "a-b", binary=True)
        hello(gw_b, "gw-b", "b-a", binary=True)
        leg = dial(gw_a, "p-a-b", "gw-b")["leg"]
        gw_b.receive_json()
        acked = []
        for seq in (65534, 65535, 65536, 65537):
            gw_a.send_bytes(frames.encode(leg, seq, 1, "audio", rc.epoch_ms(), PAYLOAD))
            gw_b.receive_bytes()
            acked.append(gw_a.receive_json()["seq"])
        assert acked == [65534, 65535, 65536, 65537]


def test_binary_frame_reaches_a_json_callee_as_json(client: TestClient) -> None:
    with (
        client.websocket_connect("/ws/peer") as gw_a,
        client.websocket_connect("/ws/peer") as center,
    ):
        hello(center, "112", "main")
        hello(gw_a, "gw-a", "main", binary=True)
        leg = dial(gw_a, "p-a-b", "112")["leg"]
        assert "leg" not in center.receive_json()  # the callee did not ask for binary
        t_ms = rc.epoch_ms()
        gw_a.send_bytes(frames.encode(leg, 17, 3, "utterance", t_ms, PAYLOAD))
        got = center.receive_json()
        expected = rc.frame("p-a-b", 17, 3, "utterance", PAYLOAD, t_ms)
        assert {k: got[k] for k in expected} == expected  # t_send_ms restored in full
        assert isinstance(got["t_recv_ms"], int)
        assert gw_a.receive_json()["seq"] == 17


def test_json_and_binary_calls_mixed_on_one_link(client: TestClient) -> None:
    client.put("/api/links/a-b", json={"link_kbps": 64, "overhead_bytes": 10})
    with (
        client.websocket_connect("/ws/peer") as gw_a,
        client.websocket_connect("/ws/peer") as gw_b,
        client.websocket_connect("/ws/peer") as loadgen,
    ):
        hello(gw_a, "gw-a", "a-b", binary=True)
        hello(gw_b, "gw-b", "b-a", binary=True)
        hello(loadgen, "lg-1", "a-b")
        leg = dial(gw_a, "p-a-b", "gw-b")["leg"]
        gw_b.receive_json()
        assert "leg" not in dial(loadgen, "lg-1-1", "gw-b")  # a JSON caller gets no leg
        assert "leg" not in gw_b.receive_json()

        loadgen.send_json(rc.frame("lg-1-1", 1, 1, "audio", PAYLOAD))
        got = gw_b.receive_json()  # a JSON frame stays JSON, even to a binary callee
        assert got["call_id"] == "lg-1-1" and base64.b64decode(got["payload_b64"]) == PAYLOAD
        assert loadgen.receive_json()["seq"] == 1

        gw_a.send_json(rc.frame("p-a-b", 1, 1, "audio", PAYLOAD))  # JSON on a binary call
        assert gw_b.receive_json()["call_id"] == "p-a-b"
        gw_a.receive_json()
        gw_a.send_bytes(frames.encode(leg, 2, 1, "audio", rc.epoch_ms(), PAYLOAD))
        assert frames.decode(gw_b.receive_bytes()).seq == 2
        gw_a.receive_json()

        link = client.get("/api/stats").json()["links"]["a-b"]
        wire = len(PAYLOAD) + 10
        assert link["calls"]["p-a-b"]["bytes_sent"] == 2 * wire
        assert link["calls"]["lg-1-1"]["bytes_sent"] == wire
        window = link["window"]
        assert window["frames"] == 3 and window["delivered"] == 3
        assert window["payload_bytes_last"] == len(PAYLOAD)


def test_bad_or_foreign_binary_frames_are_ignored(client: TestClient) -> None:
    with (
        client.websocket_connect("/ws/peer") as gw_a,
        client.websocket_connect("/ws/peer") as gw_b,
        client.websocket_connect("/ws/peer") as other,
    ):
        hello(gw_a, "gw-a", "a-b", binary=True)
        hello(gw_b, "gw-b", "b-a", binary=True)
        hello(other, "gw-c", "c-a", binary=True)
        leg = dial(gw_a, "p-a-b", "gw-b")["leg"]
        gw_b.receive_json()
        gw_a.send_bytes(b"\x01\x02")  # too short
        gw_a.send_bytes(frames.encode(leg, 1, 1, "audio", 0, PAYLOAD)[:1] + b"\x00" * 8)
        gw_a.send_bytes(frames.encode(leg + 1, 1, 1, "audio", 0, PAYLOAD))  # no such leg
        other.send_bytes(frames.encode(leg, 1, 1, "audio", 0, PAYLOAD))  # not its call
        gw_a.send_bytes(frames.encode(leg, 5, 1, "audio", rc.epoch_ms(), PAYLOAD))
        assert frames.decode(gw_b.receive_bytes()).seq == 5
        assert gw_a.receive_json()["seq"] == 5
        assert client.get("/api/stats").json()["links"]["a-b"]["calls"]["p-a-b"]["delivered"] == 1


def test_leg_is_freed_on_hangup_and_not_reused_at_once(client: TestClient) -> None:
    with (
        client.websocket_connect("/ws/peer") as gw_a,
        client.websocket_connect("/ws/peer") as gw_b,
    ):
        hello(gw_a, "gw-a", "a-b", binary=True)
        hello(gw_b, "gw-b", "b-a", binary=True)
        first = dial(gw_a, "p1-a-b", "gw-b")["leg"]
        gw_b.receive_json()
        gw_a.send_json({"type": "hangup", "call_id": "p1-a-b"})
        assert gw_b.receive_json()["type"] == "hangup"
        second = dial(gw_a, "p2-a-b", "gw-b")["leg"]
        gw_b.receive_json()
        assert second != first
        gw_a.send_bytes(frames.encode(first, 1, 1, "audio", rc.epoch_ms(), PAYLOAD))
        gw_a.send_bytes(frames.encode(second, 1, 1, "audio", rc.epoch_ms(), PAYLOAD))
        assert frames.decode(gw_b.receive_bytes()).leg == second  # the freed id carries nothing
        assert gw_a.receive_json()["call_id"] == "p2-a-b"


def test_all_legs_in_use_leaves_the_call_on_json() -> None:
    relay = Relay()
    for i in range(frames.LEG_MAX):
        assert relay._alloc_leg(f"c{i}") == i + 1  # pyright: ignore[reportPrivateUsage]
    assert relay._alloc_leg("one-more") is None  # pyright: ignore[reportPrivateUsage]
    del relay.legs[100]
    assert relay._alloc_leg("again") == 100  # pyright: ignore[reportPrivateUsage]


def test_binary_after_json_past_65535_keeps_the_full_seq(client: TestClient) -> None:
    """A peer may mix JSON and binary frames (4.3): the relay restores from the JSON seq too."""
    with (
        client.websocket_connect("/ws/peer") as gw_a,
        client.websocket_connect("/ws/peer") as gw_b,
    ):
        hello(gw_a, "gw-a", "a-b", binary=True)
        hello(gw_b, "gw-b", "b-a", binary=True)
        leg = dial(gw_a, "p-a-b", "gw-b")["leg"]
        gw_b.receive_json()
        gw_a.send_json(rc.frame("p-a-b", 70000, 1, "audio", PAYLOAD, rc.epoch_ms()))
        gw_b.receive_json()
        assert gw_a.receive_json()["seq"] == 70000
        gw_a.send_bytes(frames.encode(leg, 70001, 1, "audio", rc.epoch_ms(), PAYLOAD))
        gw_b.receive_bytes()
        assert gw_a.receive_json()["seq"] == 70001


def test_empty_binary_payload_reaches_a_json_callee(client: TestClient) -> None:
    with (
        client.websocket_connect("/ws/peer") as gw,
        client.websocket_connect("/ws/peer") as center,
    ):
        hello(gw, "gw-a", "main", binary=True)
        hello(center, "112", "main")
        leg = dial(gw, "p-a-b", "112")["leg"]
        assert "leg" not in center.receive_json()
        gw.send_bytes(frames.encode(leg, 1, 3, "utterance", rc.epoch_ms(), b""))
        got = center.receive_json()
        assert got["payload_b64"] == "" and "t_recv_ms" in got
        assert gw.receive_json()["delivered"] is True


def test_step_down_drops_queued_binary_audio_but_not_binary_text() -> None:
    """Sealed frames (#142) are binary with 16 more payload bytes; the kind is in the header."""
    now = [1_000_000]
    sealed = bytes(62)  # 62 B at 3 kbps = 165.33 ms on the wire
    with TestClient(create_app(Relay(clock=lambda: now[0]))) as client:
        client.put("/api/links/a-b", json={"latency_ms": 0})
        with (
            client.websocket_connect("/ws/peer") as gw_a,
            client.websocket_connect("/ws/peer") as gw_b,
        ):
            hello(gw_a, "gw-a", "a-b", binary=True)
            hello(gw_b, "gw-b", "b-a", binary=True)
            leg = dial(gw_a, "p-a-b", "gw-b")["leg"]
            gw_b.receive_json()
            client.put("/api/links/a-b", json={"link_kbps": 3})
            sent = [frames.encode(leg, seq, 1, "audio", now[0], sealed) for seq in (1, 2, 3)]
            sent.append(frames.encode(leg, 4, 1, "utterance", now[0], sealed))
            for data in sent:
                gw_a.send_bytes(data)
            gw_a.send_json({"type": "tier_change", "call_id": "nope", "tier": 1})
            assert gw_a.receive_json()["type"] == "tier_busy"
            now[0] += 10
            gw_a.send_json({"type": "tier_change", "call_id": "p-a-b", "tier": 2})
            assert gw_a.receive_json()["type"] == "tier_accepted"
            assert gw_b.receive_json()["type"] == "tier_changed"
            acks = [gw_a.receive_json() for _ in range(2)]
            assert [(a["seq"], a["delivered"]) for a in acks] == [(2, False), (3, False)]
            assert [gw_b.receive_bytes() for _ in range(2)] == [sent[0], sent[3]]
            acks = [gw_a.receive_json() for _ in range(2)]
            assert [(a["seq"], a["delivered"]) for a in acks] == [(1, True), (4, True)]
            assert acks[1]["t_deliver_ms"] == 1_000_330  # ~2 x 165.33 ms, not 4 x (rounded twice)
            call = client.get("/api/stats").json()["links"]["a-b"]["calls"]["p-a-b"]
            assert (call["delivered"], call["dropped"], call["dropped_stale"]) == (2, 0, 2)
