"""Merge reports into incidents (contract 6.1). Pure logic, no I/O.

Rule: a report joins an incident when it is within `MERGE_RADIUS_M` of the incident's centre and
within `MERGE_WINDOW_MS` of the incident's latest report. Reports are taken in call order.
If several incidents qualify, the one whose texts share the most words wins (contract: text
similarity is the tie-breaker), then the nearest. Distance is measured to the centre, not to the
closest member, so a row of neighbouring buildings cannot chain into one incident. Reports without
a location cannot be placed and stay as single-report incidents.

`merge_reports` recomputes everything from the full report list; with a few hundred reports this is
cheap and keeps incident ids stable (`olay-1`, `olay-2`, ... in order of first report).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Protocol

from kadem.center.priority import priority

MERGE_RADIUS_M = 60.0
MERGE_WINDOW_MS = 10 * 60 * 1000


class ReportLike(Protocol):
    """The report fields merging needs (contract 6.1 `Report`)."""

    @property
    def call_id(self) -> str: ...
    @property
    def t_call_ms(self) -> int: ...
    @property
    def lat(self) -> float | None: ...
    @property
    def lon(self) -> float | None: ...
    @property
    def people(self) -> int | None: ...
    @property
    def injured(self) -> int | None: ...
    @property
    def trapped(self) -> int | None: ...
    @property
    def hazards(self) -> int: ...
    @property
    def text(self) -> str: ...


@dataclass
class Incident:
    id: str
    lat: float | None
    lon: float | None
    report_ids: list[str] = field(default_factory=list)
    people: int | None = None
    injured: int | None = None
    trapped: int | None = None
    hazards: int = 0
    priority: float = 0.0
    first_ms: int = 0
    updated_ms: int = 0
    # running sums for the centre and the word set for the text tie-breaker
    _lat_sum: float = field(default=0.0, repr=False)
    _lon_sum: float = field(default=0.0, repr=False)
    _located: int = field(default=0, repr=False)
    _words: set[str] = field(default_factory=set, repr=False)

    def add(self, report: ReportLike) -> None:
        self.report_ids.append(report.call_id)
        if report.lat is not None and report.lon is not None:
            self._lat_sum += report.lat
            self._lon_sum += report.lon
            self._located += 1
            self.lat = self._lat_sum / self._located
            self.lon = self._lon_sum / self._located
        self.people = _max(self.people, report.people)
        self.injured = _max(self.injured, report.injured)
        self.trapped = _max(self.trapped, report.trapped)
        self.hazards |= report.hazards
        if len(self.report_ids) == 1:
            self.first_ms = self.updated_ms = report.t_call_ms
        self.first_ms = min(self.first_ms, report.t_call_ms)
        self.updated_ms = max(self.updated_ms, report.t_call_ms)
        self._words |= words(report.text)

    def as_dict(self) -> dict[str, object]:
        """Contract 6.1 `Incident` plus `first_ms` and the report count."""
        return {
            "id": self.id,
            "lat": self.lat,
            "lon": self.lon,
            "report_ids": list(self.report_ids),
            "reports": len(self.report_ids),
            "people": self.people,
            "injured": self.injured,
            "trapped": self.trapped,
            "hazards": self.hazards,
            "priority": self.priority,
            "first_ms": self.first_ms,
            "updated_ms": self.updated_ms,
        }


def _max(a: int | None, b: int | None) -> int | None:
    if a is None:
        return b
    return a if b is None else max(a, b)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, l1, p2, l2 = map(math.radians, (lat1, lon1, lat2, lon2))
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin((l2 - l1) / 2) ** 2
    return 2 * 6_371_000 * math.asin(math.sqrt(h))


_TURKISH_LOWER = str.maketrans({"I": "ı", "İ": "i"})


def words(text: str) -> set[str]:
    """Lower-cased Turkish words of three letters or more (İ→i, I→ı before `lower`)."""
    return {w for w in re.findall(r"\w+", text.translate(_TURKISH_LOWER).lower()) if len(w) >= 3}


def text_similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def merge_reports(reports: Iterable[ReportLike]) -> list[Incident]:
    """Group reports into incidents, each with its priority. Returned in order of first report."""
    incidents: list[Incident] = []
    for report in sorted(reports, key=lambda r: (r.t_call_ms, r.call_id)):
        target = _best_incident(report, incidents)
        if target is None:
            target = Incident(id=f"olay-{len(incidents) + 1}", lat=None, lon=None)
            incidents.append(target)
        target.add(report)
    for incident in incidents:
        incident.priority = priority(incident).total
    return incidents


def _best_incident(report: ReportLike, incidents: list[Incident]) -> Incident | None:
    if report.lat is None or report.lon is None:
        return None
    report_words = words(report.text)
    best: tuple[float, float, Incident] | None = None
    for incident in incidents:
        if incident.lat is None or incident.lon is None:
            continue
        if abs(report.t_call_ms - incident.updated_ms) > MERGE_WINDOW_MS:
            continue
        distance = haversine_m(report.lat, report.lon, incident.lat, incident.lon)
        if distance >= MERGE_RADIUS_M:
            continue
        key = (text_similarity(report_words, incident._words), -distance)
        if best is None or key > best[:2]:
            best = (*key, incident)
    return None if best is None else best[2]
