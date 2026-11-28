"""Panel view of the center state: Kadem off | on counters and prioritised incidents. Pure logic.

The Sahne 2 panel compares two sides, split by relay link (contract 6.2 `links.kapali` /
`links.acik`): `kapali` is Kadem off, `acik` is Kadem on. Calls on any other link (the live stage
call comes in on `main`) go by their `kadem` flag, so the live call joins the Kadem-on side. A
`call_busy_notice` on another link takes the side of an earlier call of the same caller or of
another report on that link.

A caller redials with a new call id (`lg-kapali-c01-1`, `-2`, ...), so callers are counted by the
call id without its trailing `-<n>`. First info on the panel is measured from the caller's first
dial (busy notices included), because waiting through busy signals is part of what the operator
loses; the contract counters in `links` keep measuring from the accepted call.

On the Kadem-on side a busy notice of a caller who then got through is a tier step-down
(`fallbacks`), not a busy signal: the caller never heard "busy". The live stage call is left out of
the side counters (it is not one of the 40 synthetic callers) and only shows as `live`; it still
joins the incidents. Incident ids come from their first report, so they stay put when a late report
changes the order.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from kadem.center.merge import merge_reports
from kadem.center.priority import priority

SIDES = ("off", "on")
LINK_SIDE = {"kapali": "off", "acik": "on"}  # the two Sahne 2 links (contract 6.2, 7)
TEXT_PREVIEW_CHARS = 160


class PanelReport(Protocol):
    """The report fields the panel needs (contract 6.1 `Report` plus `reached`/`label`)."""

    @property
    def call_id(self) -> str: ...
    @property
    def link(self) -> str: ...
    @property
    def kadem(self) -> bool: ...
    @property
    def live(self) -> bool: ...
    @property
    def tier(self) -> int: ...
    @property
    def t_call_ms(self) -> int: ...
    @property
    def t_first_info_ms(self) -> int | None: ...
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
    @property
    def label(self) -> str: ...
    @property
    def reached(self) -> bool: ...


@dataclass(frozen=True)
class BusyNotice:
    """One `call_busy_notice` with reason `no_capacity` (the caller heard "line busy")."""

    call_id: str
    link: str
    t_ms: int


def caller_key(call_id: str) -> str:
    """`lg-kapali-c01-3` -> `lg-kapali-c01`; ids without a numeric suffix stay as they are."""
    stem, sep, n = call_id.rpartition("-")
    return stem if sep and stem and n.isdigit() else call_id


def side_of(kadem: bool) -> str:
    return "on" if kadem else "off"


def report_side(report: PanelReport) -> str:
    """`kapali` -> off, `acik` -> on; other links (the live call on `main`) by the `kadem` flag."""
    return LINK_SIDE.get(report.link) or side_of(report.kadem)


@dataclass
class _Side:
    callers: set[str] = field(default_factory=set)
    accepted: set[str] = field(default_factory=set)
    reached: set[str] = field(default_factory=set)
    busy_callers: set[str] = field(default_factory=set)
    busy_signals: int = 0
    fallbacks: int = 0
    calls: int = 0
    live: int = 0

    def as_dict(self, first_info: list[int]) -> dict[str, Any]:
        return {
            "callers": len(self.callers),
            "calls": self.calls,
            "reached": len(self.reached),
            # callers whose every attempt so far was busy (they are redialling or gave up)
            "busy": len(self.busy_callers - self.accepted),
            "busy_signals": self.busy_signals,
            "fallbacks": self.fallbacks,
            "first_info_ms": first_info,
            "first_info_median_ms": statistics.median(first_info) if first_info else None,
            "live": self.live,
        }


def side_counters(
    reports: Iterable[PanelReport], busy: Sequence[BusyNotice]
) -> dict[str, dict[str, Any]]:
    """Counters for the Kadem off and on halves of the panel."""
    everything = list(reports)
    reports = [r for r in everything if not r.live]
    live_keys = {caller_key(r.call_id) for r in everything if r.live}
    sides = {name: _Side() for name in SIDES}
    key_side: dict[str, str] = {}
    link_side: dict[str, str] = {}
    first_dial: dict[str, int] = {}
    for r in reports:
        key = caller_key(r.call_id)
        key_side[key] = report_side(r)
        link_side.setdefault(r.link, report_side(r))
        first_dial[key] = min(first_dial.get(key, r.t_call_ms), r.t_call_ms)
    busy = [b for b in busy if caller_key(b.call_id) not in live_keys]
    for b in busy:
        key = caller_key(b.call_id)
        first_dial[key] = min(first_dial.get(key, b.t_ms), b.t_ms)

    accepted = set(key_side)
    for b in busy:
        key = caller_key(b.call_id)
        name = LINK_SIDE.get(b.link) or key_side.get(key) or link_side.get(b.link)
        if name is None:
            continue
        side = sides[name]
        side.callers.add(key)
        side.busy_callers.add(key)
        if name == "on" and key in accepted:
            side.fallbacks += 1
        else:
            side.busy_signals += 1

    first_info: dict[str, list[int]] = {name: [] for name in SIDES}
    for r in reports:
        key = caller_key(r.call_id)
        name = report_side(r)
        side = sides[name]
        side.callers.add(key)
        side.accepted.add(key)
        side.calls += 1
        if r.reached:
            side.reached.add(key)
        if r.t_first_info_ms is not None:
            first_info[name].append(r.t_first_info_ms - first_dial[key])
    for r in everything:
        if r.live:
            sides[report_side(r)].live += 1
    return {name: sides[name].as_dict(sorted(first_info[name])) for name in SIDES}


def incidents(reports: Iterable[PanelReport]) -> list[dict[str, Any]]:
    """Reached reports merged into incidents per side, highest priority first (contract 6.1)."""
    reached = [r for r in reports if r.reached]
    out: list[dict[str, Any]] = []
    for name in SIDES:
        members = [r for r in reached if report_side(r) == name]
        by_id = {r.call_id: r for r in members}
        for inc in merge_reports(members):
            rs = [by_id[i] for i in inc.report_ids]
            parts = priority(inc)
            texts = [r.text for r in sorted(rs, key=lambda r: r.t_call_ms) if r.text]
            item = inc.as_dict()
            item.update(
                id=f"{name}-{inc.report_ids[0]}",
                side=name,
                priority_parts={
                    "trapped": parts.trapped,
                    "injured": parts.injured,
                    "hazards": parts.hazards,
                    "reports": parts.reports,
                },
                live=any(r.live for r in rs),
                labels=[r.label for r in rs if r.label],
                tiers=sorted({r.tier for r in rs}),
                text=texts[0][:TEXT_PREVIEW_CHARS] if texts else "",
            )
            out.append(item)
    out.sort(key=lambda i: (SIDES.index(i["side"]), -i["priority"], i["first_ms"]))
    return out
