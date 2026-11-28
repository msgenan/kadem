from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from kadem.center.app import create_app
from kadem.center.state import CenterState


@pytest.fixture
def state() -> CenterState:
    return CenterState()


@pytest.fixture
def client(state: CenterState) -> Iterator[TestClient]:
    with TestClient(create_app(state, connect_relay=False)) as c:
        yield c


def add_call(state: CenterState, call_id: str) -> None:
    state.handle(
        {
            "type": "call_incoming",
            "call_id": call_id,
            "tier": 1,
            "kadem": True,
            "live": False,
            "caller": {"id": call_id},
            "link": "acik",
            "t_ms": 0,
        },
        now_ms=0,
    )


def test_state_and_reset(client: TestClient, state: CenterState) -> None:
    add_call(state, "c01")
    body = client.get("/api/state").json()
    assert body["links"]["acik"]["calls"] == 1
    assert [r["call_id"] for r in body["reports"]] == ["c01"]
    assert body["relay"] == {"connected": False}

    assert client.post("/api/reset").json()["reports"] == []
    assert client.get("/api/state").json()["reports"] == []


def test_panel_websocket_pushes_changes(client: TestClient, state: CenterState) -> None:
    with client.websocket_connect("/ws/panel") as ws:
        assert ws.receive_json()["reports"] == []
        add_call(state, "c02")
        pushed = ws.receive_json()
        assert [r["call_id"] for r in pushed["reports"]] == ["c02"]


def test_panel_page_served(client: TestClient) -> None:
    resp = client.get("/panel")
    assert resp.status_code == 200 and "112 merkezi" in resp.text


def test_live_page_and_vendored_leaflet_served(client: TestClient) -> None:
    assert "Canlı arama" in client.get("/live").text
    panel = client.get("/panel").text
    assert "/static/vendor/leaflet/leaflet.js" in panel and "unpkg" not in panel
    for path in ("/static/vendor/leaflet/leaflet.js", "/static/vendor/leaflet/leaflet.css"):
        assert client.get(path).status_code == 200
    for path in ("/static/panel.js", "/static/live.js", "/static/common.js", "/static/center.css"):
        assert client.get(path).status_code == 200


def test_live_ws_accepts_listener(client: TestClient) -> None:
    with client.websocket_connect("/ws/live") as ws:
        ws.send_text("hi")


def test_pages_and_static_files_are_revalidated(client: TestClient) -> None:
    for path in ("/panel", "/live", "/static/panel.js"):
        assert client.get(path).headers["cache-control"] == "no-cache"
    assert "cache-control" not in client.get("/api/state").headers
