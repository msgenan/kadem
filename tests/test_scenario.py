"""Checks data/scenario/callers.json against contract section 7 and the merge rule in 6.1."""

import json
import math
from collections import defaultdict
from itertools import combinations
from pathlib import Path

import pytest

SCENARIO = Path(__file__).resolve().parents[1] / "data" / "scenario" / "callers.json"
FIELDS = {"id", "label", "lat", "lon", "text", "audio", "incident"}
MERGE_RADIUS_M = 60  # contract 6.1
AVCILAR_BBOX = (40.95, 28.65, 41.02, 28.78)  # lat_min, lon_min, lat_max, lon_max


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * 6_371_000 * math.asin(math.sqrt(h))


@pytest.fixture(scope="module")
def callers() -> list[dict]:
    return json.loads(SCENARIO.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def by_incident(callers: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for c in callers:
        groups[c["incident"]].append(c)
    return groups


def test_shape(callers: list[dict]) -> None:
    assert len(callers) == 40
    assert len({c["id"] for c in callers}) == 40
    for c in callers:
        assert set(c) == FIELDS, c["id"]
        assert c["audio"].startswith("recordings/"), "audio is generated, never committed"


def test_inside_avcilar(callers: list[dict]) -> None:
    lat_min, lon_min, lat_max, lon_max = AVCILAR_BBOX
    for c in callers:
        assert lat_min < c["lat"] < lat_max and lon_min < c["lon"] < lon_max, c["id"]


def test_incidents(by_incident: dict[str, list[dict]]) -> None:
    assert 5 <= len(by_incident) <= 7
    assert max(len(g) for g in by_incident.values()) == 30


def test_same_incident_is_mergeable(by_incident: dict[str, list[dict]]) -> None:
    for name, group in by_incident.items():
        for a, b in combinations(group, 2):
            d = haversine_m((a["lat"], a["lon"]), (b["lat"], b["lon"]))
            assert d < MERGE_RADIUS_M, f"{name}: {a['id']}-{b['id']} {d:.0f} m"


def test_different_incidents_stay_apart(by_incident: dict[str, list[dict]]) -> None:
    for (na, ga), (nb, gb) in combinations(by_incident.items(), 2):
        closest = min(
            haversine_m((a["lat"], a["lon"]), (b["lat"], b["lon"])) for a in ga for b in gb
        )
        assert closest > 3 * MERGE_RADIUS_M, f"{na} vs {nb}: {closest:.0f} m"


def test_text_length(callers: list[dict]) -> None:
    # 5-12 s of speech at roughly 2-2.5 words per second
    for c in callers:
        assert 10 <= len(c["text"].split()) <= 30, c["id"]
