from fastapi.testclient import TestClient

from kadem.gateway.fake_monitor import (
    CYCLE_S,
    best_tier,
    create_app,
    empty_stats,
    fits,
    scenario_kbps,
    scenario_tier,
    stats_at,
)

WINDOW_KEYS = {
    "window_ms",
    "tx_kbps",
    "frames",
    "delivered",
    "dropped",
    "loss_pct",
    "delay_ms_p50",
    "payload_bytes_avg",
    "payload_bytes_last",
    "by_tier",
}
LINK_KEYS = {
    "link_kbps",
    "latency_ms",
    "loss_pct",
    "queue_ms_max",
    "overhead_bytes",
    "reserved_kbps",
}
LEG_KEYS = {
    "call_id",
    "pair",
    "dir",
    "role",
    "tier",
    "auto",
    "kadem",
    "verdict",
    "codec_ready",
    "tx_kbps",
}


def test_fits_follow_the_contract_formulas() -> None:
    f = fits(64)
    assert f == {"1": 9, "2": 52, "3": 581, "g711": 1, "amr": 5, "g729": 8, "tier3_kbps": 0.11}
    # admission edge: 0.9 x 6.67 kbps is just over 6, so one tier-1 call fits, not two
    assert fits(6.67)["1"] == 1
    assert fits(3) == {"1": 0, "2": 2, "3": 27, "g711": 0, "amr": 0, "g729": 0, "tier3_kbps": 0.11}
    assert fits(0.6, tier3_kbps=0.2)["3"] == 3  # float noise must not lose a call
    assert fits(12.2)["amr"] == 1


def test_best_tier_uses_the_admission_rule() -> None:
    assert best_tier(64) == 1
    assert best_tier(6.67) == 1
    assert best_tier(6.6) == 2
    assert best_tier(1.23) == 2
    assert best_tier(1.2) == 3


def test_scenario_steps_down_to_tier_3_and_back_up() -> None:
    tiers = [scenario_tier(i * 0.25, "a-b") for i in range(int(CYCLE_S * 4))]
    changes = [t for i, t in enumerate(tiers) if i == 0 or t != tiers[i - 1]]
    assert changes == [1, 2, 3, 2, 1]
    # the two directions are out of phase, so the columns differ on stage
    assert scenario_tier(26, "a-b") == 3
    assert scenario_tier(26, "b-a") == 1


def test_stats_match_the_contract_shape() -> None:
    stats = stats_at(26.0)
    assert set(stats) == {"t_ms", "links", "peers"}
    assert set(stats["links"]) == {"a-b", "b-a"}
    for name, link in stats["links"].items():
        assert set(link) >= LINK_KEYS
        assert set(link["window"]) >= WINDOW_KEYS
        tier = next(iter(link["calls"].values()))["tier"]
        assert set(link["window"]["by_tier"]) == (
            {str(tier)} if link["window"]["frames"] else set()
        )
        assert link["fits"] == fits(link["link_kbps"], link["fits"]["tier3_kbps"])
        peer = f"gw-{name[0]}"
        leg = stats["peers"][peer]["legs"][0]
        assert stats["peers"][peer]["type"] == "metrics"
        assert set(leg) >= LEG_KEYS
        assert leg["dir"] == name and leg["role"] == "tx" and leg["tier"] == tier
    # tier 3 sends one AnlamPacket per 10 s, so the 2 s window is mostly empty
    assert stats["links"]["a-b"]["window"]["payload_bytes_last"] is None
    assert stats["links"]["a-b"]["window"]["tx_kbps"] == 0
    window = stats_at(30.5)["links"]["a-b"]["window"]
    assert window["payload_bytes_last"] > 100
    assert 0.3 < window["tx_kbps"] < 0.8


def test_lagging_tier_shows_queue_and_loss() -> None:
    # 10 s: a-b narrows to 3 kbps but the gateway is still on tier 1 for 1.5 s
    window = stats_at(10.5)["links"]["a-b"]["window"]
    assert window["loss_pct"] > 0
    assert window["delay_ms_p50"] > 400
    settled = stats_at(15)["links"]["a-b"]["window"]
    assert settled["loss_pct"] == 0


def test_manual_hold_overrides_the_scenario() -> None:
    stats = stats_at(0, manual={"a-b": {"link_kbps": 0.5}})
    assert stats["links"]["a-b"]["link_kbps"] == 0.5
    assert stats["peers"]["gw-a"]["legs"][0]["tier"] == 3
    assert stats["links"]["b-a"]["link_kbps"] == scenario_kbps(0, "b-a")


def test_empty_stats_have_no_links() -> None:
    assert empty_stats(1.0) == {"t_ms": 1000, "links": {}, "peers": {}}


def test_app_serves_page_stream_and_link_control() -> None:
    with TestClient(create_app(start_s=26)) as client:
        assert client.get("/dashboard").status_code == 200
        assert client.get("/dashboard/dashboard.js").status_code == 200
        assert client.get("/dashboard/dashboard-terraces.webp").status_code == 200
        assert client.get("/dashboard/../pyproject.toml").status_code == 404
        with client.websocket_connect("/ws/monitor") as ws:
            assert ws.receive_json()["peers"]["gw-a"]["legs"][0]["tier"] == 3
        with client.websocket_connect("/ws/monitor?empty=1") as ws:
            assert ws.receive_json()["links"] == {}
        assert client.put("/api/links/b-a", json={"link_kbps": 0.4}).json()["link_kbps"] == 0.4
        with client.websocket_connect("/ws/monitor") as ws:
            assert ws.receive_json()["links"]["b-a"]["fits"]["g711"] == 0
        assert client.put("/api/links/x-y", json={"link_kbps": 1}).status_code == 404


def test_preset_values_reach_the_link_and_the_tier() -> None:
    # dashboard presets: Yoğun 8 kbps keeps tier 1, Daralmış 1.5 tier 2, Afet 0.4 tier 3
    for kbps, tier in ((64, 1), (8, 1), (1.5, 2), (0.4, 3)):
        stats = stats_at(0, manual={"a-b": {"link_kbps": kbps, "latency_ms": 300, "loss_pct": 2}})
        assert stats["peers"]["gw-a"]["legs"][0]["tier"] == tier
        link = stats["links"]["a-b"]
        assert (link["latency_ms"], link["loss_pct"]) == (300, 2)
    settled = stats_at(0.5, manual={"a-b": {"link_kbps": 64, "latency_ms": 600}})["links"]["a-b"][
        "window"
    ]
    assert settled["delay_ms_p50"] >= 600


def test_kopuk_preset_delivers_nothing() -> None:
    window = stats_at(0.5, manual={"a-b": {"link_kbps": 0.01, "loss_pct": 100}})["links"]["a-b"][
        "window"
    ]
    assert window["delivered"] == 0
    assert window["tx_kbps"] == 0
    assert window["delay_ms_p50"] is None


def test_put_link_accepts_latency_and_loss() -> None:
    with TestClient(create_app()) as client:
        body = {"link_kbps": 1.5, "latency_ms": 300, "loss_pct": 2}
        link = client.put("/api/links/a-b", json=body).json()
        assert (link["link_kbps"], link["latency_ms"], link["loss_pct"]) == (1.5, 300, 2)
        assert client.put("/api/links/a-b", json={"loss_pct": 101}).status_code == 422
