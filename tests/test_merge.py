import json
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import pytest

from kadem.center.merge import (
    MERGE_RADIUS_M,
    MERGE_WINDOW_MS,
    haversine_m,
    merge_reports,
    text_similarity,
    words,
)
from kadem.codecs.anlam import Hazard
from kadem.codecs.fields import extract_counts, extract_hazards

SCENARIO = Path(__file__).resolve().parents[1] / "data" / "scenario" / "callers.json"
BASE = (40.979007, 28.725529)  # Avcılar


@dataclass(frozen=True)
class R:
    call_id: str
    t_call_ms: int = 0
    lat: float | None = BASE[0]
    lon: float | None = BASE[1]
    people: int | None = None
    injured: int | None = None
    trapped: int | None = None
    hazards: int = 0
    text: str = ""


def north(metres: float) -> float:
    """Latitude `metres` north of BASE."""
    return BASE[0] + metres / 111_320


def test_haversine_matches_known_distance() -> None:
    assert math.isclose(haversine_m(BASE[0], BASE[1], north(100), BASE[1]), 100, rel_tol=0.01)


def test_turkish_words_and_similarity() -> None:
    assert words("Yelkovan SOKAK, İçeride 3 kişi") == {"yelkovan", "sokak", "içeride", "kişi"}
    assert words("IŞIK") == {"ışık"}
    assert text_similarity({"a1", "b22"}, {"b22"}) == 0.5
    assert text_similarity(set(), {"x"}) == 0.0


def test_close_reports_merge_and_aggregate() -> None:
    incidents = merge_reports(
        [
            R("a", 0, north(0), people=3, trapped=1, hazards=Hazard.GAS),
            R("b", 60_000, north(30), people=8, injured=2, hazards=Hazard.FIRE),
        ]
    )
    assert len(incidents) == 1
    inc = incidents[0]
    assert inc.report_ids == ["a", "b"]
    assert (inc.people, inc.injured, inc.trapped) == (8, 2, 1)
    assert inc.hazards == Hazard.GAS | Hazard.FIRE
    assert inc.lat is not None and math.isclose(inc.lat, north(15), abs_tol=1e-7)
    assert (inc.first_ms, inc.updated_ms) == (0, 60_000)
    assert inc.priority > 0


def test_far_or_late_reports_stay_apart() -> None:
    far = merge_reports([R("a"), R("b", lat=north(MERGE_RADIUS_M + 40))])
    late = merge_reports([R("a"), R("b", t_call_ms=MERGE_WINDOW_MS + 1, lat=north(10))])
    assert len(far) == 2 and len(late) == 2


def test_window_counts_from_latest_report() -> None:
    step = MERGE_WINDOW_MS // 2
    reports = [R(f"r{i}", i * step, north(i)) for i in range(4)]  # 15 min overall, 5 min apart
    assert len(merge_reports(reports)) == 1


def test_text_breaks_ties_between_two_nearby_incidents() -> None:
    reports = [
        R("x1", 0, north(0), text="Kumru Sokak yedi numara yangın"),
        R("y1", 1, north(70), text="Ilgaz Çıkmazı üç numara çöktü"),
        # 35 m from both centres; the text names the second building
        R("z", 2, north(35), text="Ilgaz Çıkmazı'nda bina çöktü"),
    ]
    incidents = merge_reports(reports)
    assert [i.report_ids for i in incidents] == [["x1"], ["y1", "z"]]


def test_no_chaining_along_a_street() -> None:
    # Every report is 40 m from the previous one. Nearest-member linking would make one 200 m
    # incident; measuring to the centre keeps each incident within two merge radii.
    reports = [R(f"r{i}", i, north(40 * i)) for i in range(6)]
    by_id = {r.call_id: r for r in reports}
    incidents = merge_reports(reports)
    assert len(incidents) >= 2
    for inc in incidents:
        lats = [by_id[rid].lat for rid in inc.report_ids]
        spread = haversine_m(min(lats), BASE[1], max(lats), BASE[1])  # type: ignore[type-var]
        assert spread < 2 * MERGE_RADIUS_M


def test_reports_without_location_stay_single_and_ids_are_stable() -> None:
    reports = [R("a"), R("b", 1, lat=None, lon=None), R("c", 2, north(5))]
    incidents = merge_reports(reports)
    assert [i.id for i in incidents] == ["olay-1", "olay-2"]
    assert [i.report_ids for i in incidents] == [["a", "c"], ["b"]]
    assert incidents[1].lat is None
    assert [i.id for i in merge_reports(list(reversed(reports)))] == ["olay-1", "olay-2"]


@pytest.mark.skipif(not SCENARIO.exists(), reason="scenario file lands with #7")
def test_scenario_merges_to_its_true_incidents() -> None:
    callers = json.loads(SCENARIO.read_text(encoding="utf-8"))
    reports = []
    for i, c in enumerate(callers):
        counts = extract_counts(c["text"])
        reports.append(
            R(
                c["id"],
                t_call_ms=i * 5_000,
                lat=c["lat"],
                lon=c["lon"],
                people=counts.people,
                injured=counts.injured,
                trapped=counts.trapped,
                hazards=int(extract_hazards(c["text"])),
                text=c["text"],
            )
        )
    truth = {c["id"]: c["incident"] for c in callers}
    incidents = merge_reports(reports)

    labels_per_incident = [{truth[r] for r in inc.report_ids} for inc in incidents]
    assert all(len(labels) == 1 for labels in labels_per_incident), labels_per_incident
    incidents_per_label: dict[str, int] = defaultdict(int)
    for labels in labels_per_incident:
        incidents_per_label[labels.pop()] += 1
    assert set(incidents_per_label.values()) == {1}, incidents_per_label
    assert len(incidents) == len(set(truth.values()))

    top = max(incidents, key=lambda inc: inc.priority)
    assert len(top.report_ids) == max(len(inc.report_ids) for inc in incidents)
