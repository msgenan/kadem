"""Panel view of the center state: Kadem off | on counters and prioritised incidents. Pure logic.

The Sahne 2 panel compares two sides. A report's side comes from its `kadem` flag, so the live
stage call (link `main`, Kadem on) lands on the "on" side next to the synthetic Kadem-on callers.
A `call_busy_notice` carries only `call_id` and `link`; its side is taken from an earlier call of
the same caller, else from another report on that link, else from the load generator's link names.

A caller redials with a new call id (`lg-kapali-c01-1`, `-2`, ...), so callers are counted by the
call id without its trailing `-<n>`. First info on the panel is measured from the caller's first
dial (busy notices included), because waiting through busy signals is part of what the operator
loses; the contract counters in `links` keep measuring from the accepted call.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from kadem.center.merge import merge_reports
from kadem.center.priority import priority

SIDES = ("off", "on")
LINK_SIDE_FALLBACK = {"kapali": "off", "acik": "on"}  # load generator links (contract 7)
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


@dataclass
class _Side:
    callers: set[str] = field(default_factory=set)
    accepted: set[str] = field(default_factory=set)
    reached: set[str] = field(default_factory=set)
    busy_callers: set[str] = field(default_factory=set)
    busy_signals: int = 0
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
            "first_info_ms": first_info,
            "first_info_median_ms": statistics.median(first_info) if first_info else None,
            "live": self.live,
        }


def side_counters(
    reports: Iterable[PanelReport], busy: Sequence[BusyNotice]
) -> dict[str, dict[str, Any]]:
    """Counters for the Kadem off and on halves of the panel."""
    reports = list(reports)
    sides = {name: _Side() for name in SIDES}
    key_side: dict[str, str] = {}
    link_side: dict[str, str] = {}
    first_dial: dict[str, int] = {}
    for r in reports:
        key = caller_key(r.call_id)
        key_side[key] = side_of(r.kadem)
        link_side.setdefault(r.link, side_of(r.kadem))
        first_dial[key] = min(first_dial.get(key, r.t_call_ms), r.t_call_ms)
    for b in busy:
        key = caller_key(b.call_id)
        first_dial[key] = min(first_dial.get(key, b.t_ms), b.t_ms)

    for b in busy:
        key = caller_key(b.call_id)
        name = key_side.get(key) or link_side.get(b.link) or LINK_SIDE_FALLBACK.get(b.link)
        if name is None:
            continue
        side = sides[name]
        side.callers.add(key)
        side.busy_callers.add(key)
        side.busy_signals += 1

    first_info: dict[str, list[int]] = {name: [] for name in SIDES}
    for r in reports:
        key = caller_key(r.call_id)
        name = side_of(r.kadem)
        side = sides[name]
        side.callers.add(key)
        side.accepted.add(key)
        side.calls += 1
        side.live += int(r.live)
        if r.reached:
            side.reached.add(key)
        if r.t_first_info_ms is not None:
            first_info[name].append(r.t_first_info_ms - first_dial[key])
    return {name: sides[name].as_dict(sorted(first_info[name])) for name in SIDES}


def incidents(reports: Iterable[PanelReport]) -> list[dict[str, Any]]:
    """Reached reports merged into incidents per side, highest priority first (contract 6.1)."""
    reached = [r for r in reports if r.reached]
    out: list[dict[str, Any]] = []
    for name in SIDES:
        members = [r for r in reached if side_of(r.kadem) == name]
        by_id = {r.call_id: r for r in members}
        for inc in merge_reports(members):
            rs = [by_id[i] for i in inc.report_ids]
            parts = priority(inc)
            texts = [r.text for r in sorted(rs, key=lambda r: r.t_call_ms) if r.text]
            item = inc.as_dict()
            item.update(
                id=f"{name}-{inc.id}",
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
