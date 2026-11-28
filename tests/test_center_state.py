import base64
from typing import Any

from kadem.center.state import (
    REACHED_AUDIO_MS,
    UTTERANCE_GAP_MS,
    CenterState,
    audio_duration_ms,
)
from kadem.codecs import anlam


def incoming(call_id: str, kadem: bool, link: str = "acik", t_ms: int = 1_000) -> dict[str, Any]:
    return {
        "type": "call_incoming",
        "call_id": call_id,
        "to": "112",
        "tier": 1,
        "kadem": kadem,
        "live": False,
        "caller": {"id": call_id, "label": f"Arayan {call_id}"},
        "link": link,
        "t_ms": t_ms,
    }


def frame(call_id: str, kind: str, payload: bytes, t_recv: int, tier: int = 1) -> dict[str, Any]:
    return {
        "type": "frame",
        "call_id": call_id,
        "seq": 0,
        "tier": tier,
        "kind": kind,
        "t_send_ms": t_recv - 50,
        "t_recv_ms": t_recv,
        "payload_b64": base64.b64encode(payload).decode(),
    }


def opus_frame() -> bytes:
    """Tier-1 payload: 3 Opus packets of 15 bytes, each prefixed by its length = 60 ms."""
    return (bytes([15]) + b"o" * 15) * 3


INTRO = anlam.encode(
    anlam.AnlamFields(
        location=anlam.Location(lat_e5=4_097_901, lon_e5=2_872_553),
        counts=anlam.Counts(people=8, injured=2, trapped=3, hazards=anlam.Hazard.GAS),
    )
)
UTTERANCE = anlam.encode(
    anlam.AnlamFields(
        counts=anlam.Counts(people=5, trapped=4),
        text="Yelkovan Sokak on dört numara çöktü",
    )
)


def test_audio_duration() -> None:
    assert audio_duration_ms(1, opus_frame()) == 60
    assert audio_duration_ms(2, bytes([4]) + b"\x00" * 44) == 320
    assert audio_duration_ms(1, b"") == 0


def test_kadem_on_intro_gives_reach_and_first_info() -> None:
    s = CenterState()
    s.handle(incoming("c01", kadem=True, t_ms=1_000), now_ms=0)
    s.handle(frame("c01", "intro", INTRO, t_recv=1_450), now_ms=10)
    s.handle(frame("c01", "utterance", UTTERANCE, t_recv=4_000), now_ms=20)

    r = s.reports["c01"]
    assert r.reached and r.t_first_info_ms == 1_450
    assert (r.lat, r.lon) == (40.97901, 28.72553)
    # counts keep the highest value seen; hazards accumulate
    assert (r.people, r.injured, r.trapped) == (8, 2, 4)
    assert r.hazards == int(anlam.Hazard.GAS)
    assert r.text == "Yelkovan Sokak on dört numara çöktü"
    assert s.link_counters()["acik"]["first_info_median_ms"] == 450


def test_kadem_off_reached_after_three_seconds_of_audio() -> None:
    s = CenterState()
    s.handle(incoming("c02", kadem=False, link="kapali"), now_ms=0)
    frames_needed = REACHED_AUDIO_MS // 60
    for i in range(frames_needed - 1):
        s.handle(frame("c02", "audio", opus_frame(), t_recv=2_000 + 60 * i), now_ms=60 * i)
    assert not s.reports["c02"].reached
    s.handle(frame("c02", "audio", opus_frame(), t_recv=9_000), now_ms=60 * frames_needed)
    assert s.reports["c02"].reached
    assert s.link_counters()["kapali"]["reached"] == 1


def test_kadem_off_first_info_is_end_of_first_utterance() -> None:
    s = CenterState()
    s.handle(incoming("c03", kadem=False, link="kapali", t_ms=1_000), now_ms=0)
    for i in range(10):
        s.handle(frame("c03", "audio", opus_frame(), t_recv=1_200 + 60 * i), now_ms=60 * i)
    assert s.reports["c03"].t_first_info_ms is None
    s.tick(now_ms=540 + UTTERANCE_GAP_MS)
    assert s.reports["c03"].t_first_info_ms == 1_200 + 60 * 9
    # later audio does not move it
    s.handle(frame("c03", "audio", opus_frame(), t_recv=9_000), now_ms=5_000)
    assert s.reports["c03"].t_first_info_ms == 1_740


def test_hangup_closes_first_utterance() -> None:
    s = CenterState()
    s.handle(incoming("c04", kadem=False, link="kapali"), now_ms=0)
    s.handle(frame("c04", "audio", opus_frame(), t_recv=2_000), now_ms=0)
    s.handle({"type": "hangup", "call_id": "c04"}, now_ms=10)
    r = s.reports["c04"]
    assert r.ended and r.t_first_info_ms == 2_000


def test_tier_change_bad_packet_and_unknown_call() -> None:
    s = CenterState()
    s.handle(incoming("c05", kadem=True), now_ms=0)
    s.handle({"type": "tier_changed", "call_id": "c05", "tier": 3}, now_ms=0)
    s.handle(frame("c05", "utterance", b"\xff\x00garbage", t_recv=5), now_ms=0)
    s.handle(frame("nope", "intro", INTRO, t_recv=5), now_ms=0)
    r = s.reports["c05"]
    assert r.tier == 3 and r.tiers == [1, 3]
    assert not r.reached and "nope" not in s.reports


def test_busy_reset_and_snapshot_shape() -> None:
    s = CenterState()
    s.handle(incoming("c06", kadem=False, link="kapali"), now_ms=0)
    s.record_busy("kapali")
    snap = s.snapshot()
    assert set(snap) >= {"links", "incidents", "reports"}
    assert snap["links"]["kapali"]["busy"] == 1 and snap["links"]["kapali"]["calls"] == 1
    v = s.version
    s.reset()
    assert s.version > v
    assert s.snapshot()["links"] == {} and s.snapshot()["reports"] == []
