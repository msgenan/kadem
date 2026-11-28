"""`WS /ws/live` (contract 6.2): the live call's decoded PCM and its text, pushed to the live view.

Binary messages are PCM s16le mono 24 kHz (contract 2). Text messages are JSON:
- `{"type":"text","call_id",...,"kind":"intro"|"utterance","text",...}` for each AnlamPacket,
- `{"type":"audio_unavailable","call_id","tier","reason"}` once per call and tier we cannot decode.

Tier 1 (Opus) is decoded with `kadem.codecs.opus`. Tier 2 (Mimi) needs torch and the model on the
center machine, which the center does not load; the live view then shows the text only.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from kadem.center.state import Report
from kadem.codecs import anlam

log = logging.getLogger("kadem.center")

QUEUE_MAX = 500  # about 30 s of tier-1 frames; older items are dropped when the view lags


class LiveHub:
    """Collects live-call output from `CenterState.live_sink` and fans it out to websockets."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes | str] = asyncio.Queue(maxsize=QUEUE_MAX)
        self._decoders: dict[str, Any] = {}
        self._unavailable: set[tuple[str, int]] = set()

    def sink(self, report: Report, kind: str, tier: int, payload: bytes) -> None:
        if kind == "audio":
            pcm = self._decode_audio(report.call_id, tier, payload)
            if pcm:
                self._put(pcm)
        elif kind in ("intro", "utterance"):
            self._put(
                json.dumps(self._text_message(report, kind, tier, payload), ensure_ascii=False)
            )

    def _put(self, item: bytes | str) -> None:
        if self.queue.full():
            self.queue.get_nowait()
        self.queue.put_nowait(item)

    def _decode_audio(self, call_id: str, tier: int, payload: bytes) -> bytes:
        if tier != 1:
            self._note_unavailable(call_id, tier, "Mimi çözücü merkezde yüklü değil")
            return b""
        decoder = self._decoders.get(call_id)
        if decoder is None:
            try:
                from kadem.codecs.opus import OpusDecoder

                decoder = self._decoders[call_id] = OpusDecoder()
            except Exception as exc:  # PyAV without libopus
                self._note_unavailable(call_id, tier, f"Opus çözücü açılamadı: {exc}")
                return b""
        try:
            return decoder.decode_frame(payload)
        except Exception as exc:
            log.warning("cannot decode live audio on %s: %s", call_id, exc)
            return b""

    def _note_unavailable(self, call_id: str, tier: int, reason: str) -> None:
        if (call_id, tier) in self._unavailable:
            return
        self._unavailable.add((call_id, tier))
        msg = {"type": "audio_unavailable", "call_id": call_id, "tier": tier, "reason": reason}
        self._put(json.dumps(msg, ensure_ascii=False))

    @staticmethod
    def _text_message(report: Report, kind: str, tier: int, payload: bytes) -> dict[str, Any]:
        msg: dict[str, Any] = {
            "type": "text",
            "call_id": report.call_id,
            "label": report.label,
            "kind": kind,
            "tier": tier,
            "received_ms": report.received_ms,
        }
        try:
            fields = anlam.decode(payload)
        except Exception:
            return {**msg, "text": ""}
        msg["text"] = fields.text or ""
        if fields.location is not None:
            msg["lat"] = fields.location.lat_e5 / 100_000
            msg["lon"] = fields.location.lon_e5 / 100_000
        if fields.counts is not None:
            msg["people"] = fields.counts.people
            msg["injured"] = fields.counts.injured
            msg["trapped"] = fields.counts.trapped
            msg["hazards"] = int(fields.counts.hazards)
        return msg

    def reset(self) -> None:
        self._decoders.clear()
        self._unavailable.clear()
