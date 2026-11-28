"""Center state (contract section 6.1): calls, reports and per-link counters. Pure logic, no I/O.

Times in reports (`t_call_ms`, `t_first_info_ms`, `received_ms`) are relay clock times taken from
the messages. Utterance gaps are measured on the center's own monotonic clock (`now_ms` arguments),
because the relay and center clocks are not synchronised.
"""

from __future__ import annotations

import base64
import binascii
import logging
import statistics
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from kadem.center import view
from kadem.center.summary import Summarizer
from kadem.codecs import anlam

log = logging.getLogger("kadem.center")

REACHED_AUDIO_MS = 3000  # Kadem off: reached after this much delivered audio (contract 6.1)
UTTERANCE_GAP_MS = 700  # Kadem off: a pause this long ends the caller's first utterance
OPUS_PACKET_MS = 20
MIMI_FRAME_MS = 80
TEXT_KINDS = ("intro", "utterance")
LINE_BUSY = "no_capacity"  # the only busy reason that means "line busy" (contract 4.2)


@dataclass
class Report:
    call_id: str
    caller_id: str
    link: str
    kadem: bool
    live: bool
    tier: int
    t_call_ms: int
    t_first_info_ms: int | None = None
    lat: float | None = None
    lon: float | None = None
    people: int | None = None
    injured: int | None = None
    trapped: int | None = None
    hazards: int = 0
    text: str = ""
    received_ms: int | None = None
    # bookkeeping, also shown on the panel
    label: str = ""
    reached: bool = False
    ended: bool = False
    audio_ms: int = 0
    tiers: list[int] = field(default_factory=list)


# Called for every frame of a `live:true` call: (report, kind, tier, payload); see `center.live`.
LiveSink = Callable[[Report, str, int, bytes], None]


@dataclass
class _CallTrack:
    """Per-call bookkeeping that is not part of the report."""

    first_burst_last_recv: int | None = None  # relay time of the last audio frame so far
    last_audio_local: int | None = None  # center time of that frame
    first_info_done: bool = False


def audio_duration_ms(tier: int, payload: bytes) -> int:
    """Duration of one audio frame payload (contract section 3)."""
    if tier == 2:
        return payload[0] * MIMI_FRAME_MS if payload else 0
    packets, i = 0, 0
    while i < len(payload):
        i += 1 + payload[i]
        packets += 1
    return packets * OPUS_PACKET_MS


def _merge_count(old: int | None, new: int | None) -> int | None:
    if new is None:
        return old
    return new if old is None else max(old, new)


class CenterState:
    def __init__(self, summarizer: Summarizer | None = None) -> None:
        self.reports: dict[str, Report] = {}
        self._tracks: dict[str, _CallTrack] = {}
        self.busy: dict[str, int] = {}
        self.busy_notices: list[view.BusyNotice] = []
        self.relay_connected = False
        self.live_sink: LiveSink | None = None
        self.summarizer = summarizer or Summarizer()  # template only unless given a client
        self.version = 0

    def _changed(self) -> None:
        self.version += 1

    # --- inputs ------------------------------------------------------------------------------

    def handle(self, msg: dict[str, Any], now_ms: int) -> None:
        """Apply one message from the relay. `now_ms` is the center's monotonic clock."""
        kind = msg.get("type")
        if kind == "call_incoming":
            self._call_incoming(msg)
        elif kind == "frame":
            self._frame(msg, now_ms)
        elif kind == "tier_changed":
            report = self.reports.get(str(msg.get("call_id")))
            if report is not None:
                report.tier = int(msg["tier"])
                report.tiers.append(report.tier)
                self._changed()
        elif kind == "hangup":
            self._hangup(str(msg.get("call_id")))
        elif kind == "call_busy_notice":
            self._busy_notice(msg)
        elif kind != "welcome":
            log.debug("ignoring relay message %r", kind)

    def record_busy(self, link: str) -> None:
        """Count one busy signal on `link` (from `call_busy_notice`)."""
        self.busy[link] = self.busy.get(link, 0) + 1
        self._changed()

    def set_relay_connected(self, connected: bool) -> None:
        if connected != self.relay_connected:
            self.relay_connected = connected
            self._changed()

    def tick(self, now_ms: int) -> None:
        """Close Kadem-off first utterances that have gone quiet; pick up finished summaries."""
        if self.summarizer.take_fresh():
            self._changed()
        for call_id, track in self._tracks.items():
            if track.first_info_done or track.last_audio_local is None:
                continue
            if now_ms - track.last_audio_local >= UTTERANCE_GAP_MS:
                self._finish_first_info(call_id)

    def reset(self) -> None:
        self.reports.clear()
        self._tracks.clear()
        self.busy.clear()
        self.busy_notices.clear()
        self.summarizer.reset()
        self._changed()

    # --- message handlers ----------------------------------------------------------------------

    def _call_incoming(self, msg: dict[str, Any]) -> None:
        call_id = str(msg["call_id"])
        caller = msg.get("caller") or {}
        tier = int(msg.get("tier", 1))
        self.reports[call_id] = Report(
            call_id=call_id,
            caller_id=str(caller.get("id", "")),
            label=str(caller.get("label", "")),
            link=str(msg.get("link") or "main"),
            kadem=bool(msg.get("kadem", False)),
            live=bool(msg.get("live", False)),
            tier=tier,
            tiers=[tier],
            t_call_ms=int(msg.get("t_ms", 0)),
        )
        self._tracks[call_id] = _CallTrack()
        self._changed()

    def _frame(self, msg: dict[str, Any], now_ms: int) -> None:
        call_id = str(msg.get("call_id"))
        report = self.reports.get(call_id)
        if report is None:
            return
        try:
            payload = base64.b64decode(msg.get("payload_b64", ""), validate=True)
        except (binascii.Error, ValueError):
            log.warning("bad payload_b64 on %s", call_id)
            return
        t_recv = int(msg.get("t_recv_ms", 0))
        kind = msg.get("kind")
        if kind == "audio":
            self._audio(report, int(msg.get("tier", report.tier)), payload, t_recv, now_ms)
        elif kind in TEXT_KINDS:
            self._text(report, payload, t_recv)
        self._changed()
        if report.live and self.live_sink is not None:
            try:
                self.live_sink(report, str(kind), int(msg.get("tier", report.tier)), payload)
            except Exception:  # the live view must never break call handling
                log.exception("live sink failed on %s", call_id)

    def _audio(self, report: Report, tier: int, payload: bytes, t_recv: int, now_ms: int) -> None:
        report.audio_ms += audio_duration_ms(tier, payload)
        report.received_ms = t_recv
        if not report.kadem and report.audio_ms >= REACHED_AUDIO_MS:
            report.reached = True
        track = self._tracks[report.call_id]
        if track.first_info_done or report.kadem:
            return
        gap = None if track.last_audio_local is None else now_ms - track.last_audio_local
        if gap is not None and gap >= UTTERANCE_GAP_MS:
            self._finish_first_info(report.call_id)
            return
        track.first_burst_last_recv = t_recv
        track.last_audio_local = now_ms

    def _text(self, report: Report, payload: bytes, t_recv: int) -> None:
        try:
            fields = anlam.decode(payload)
        except Exception as exc:  # a malformed packet must not take the center down
            log.warning("cannot decode AnlamPacket on %s: %s", report.call_id, exc)
            return
        report.received_ms = t_recv
        if report.kadem:
            # Contract 6.1 names the intro; an utterance that arrives first carries the same fields.
            report.reached = True
            if report.t_first_info_ms is None:
                report.t_first_info_ms = t_recv
        if fields.location is not None:
            report.lat = fields.location.lat_e5 / 100_000
            report.lon = fields.location.lon_e5 / 100_000
        if fields.counts is not None:
            report.people = _merge_count(report.people, fields.counts.people)
            report.injured = _merge_count(report.injured, fields.counts.injured)
            report.trapped = _merge_count(report.trapped, fields.counts.trapped)
            report.hazards |= int(fields.counts.hazards)
        if fields.text:
            report.text = f"{report.text} {fields.text}".strip()

    def _busy_notice(self, msg: dict[str, Any]) -> None:
        reason = msg.get("reason")
        if reason != LINE_BUSY:
            log.info("call %s failed on the relay: %s", msg.get("call_id"), reason)
            return
        link = str(msg.get("link") or "main")
        notice = view.BusyNotice(str(msg.get("call_id")), link, int(msg.get("t_ms", 0)))
        self.busy_notices.append(notice)
        self.record_busy(link)

    def _hangup(self, call_id: str) -> None:
        report = self.reports.get(call_id)
        if report is None:
            return
        self._finish_first_info(call_id)
        report.ended = True
        self._changed()

    def _finish_first_info(self, call_id: str) -> None:
        track = self._tracks.get(call_id)
        report = self.reports.get(call_id)
        if track is None or report is None or track.first_info_done:
            return
        track.first_info_done = True
        if not report.kadem and track.first_burst_last_recv is not None:
            report.t_first_info_ms = track.first_burst_last_recv
        self._changed()

    # --- output --------------------------------------------------------------------------------

    def link_counters(self) -> dict[str, dict[str, Any]]:
        links: dict[str, dict[str, Any]] = {}
        names = {r.link for r in self.reports.values()} | set(self.busy)
        for name in sorted(names):
            reports = [r for r in self.reports.values() if r.link == name]
            first_info = sorted(
                r.t_first_info_ms - r.t_call_ms for r in reports if r.t_first_info_ms is not None
            )
            links[name] = {
                "calls": len(reports),
                "reached": sum(r.reached for r in reports),
                "busy": self.busy.get(name, 0),
                "first_info_ms": first_info,
                "first_info_median_ms": statistics.median(first_info) if first_info else None,
            }
        return links

    def snapshot(self) -> dict[str, Any]:
        """Body of `GET /api/state` and `/ws/panel` pushes (contract 6.2)."""
        incidents = view.incidents(self.reports.values())
        self.summarizer.apply(incidents, self.reports)
        return {
            "links": self.link_counters(),
            "sides": view.side_counters(self.reports.values(), self.busy_notices),
            "incidents": incidents,
            "reports": [asdict(r) for r in self.reports.values()],
            "relay": {"connected": self.relay_connected},
            "version": self.version,
        }
