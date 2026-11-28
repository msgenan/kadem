"""`WS /ws/live` (contract 6.2): the live call's decoded PCM and its text, pushed to the live view.

Binary messages are PCM s16le mono 24 kHz (contract 2). Text messages are JSON:
- `{"type":"text","call_id",...,"kind":"intro"|"utterance","text",...}` for each AnlamPacket,
- `{"type":"audio_unavailable","call_id","tier","reason"}` once per call and tier we cannot decode.

Tier 1 (Opus) is decoded with `kadem.codecs.opus`, tier 2 (Mimi) with `kadem.codecs.neural`. Mimi
needs the `models` extra; the center loads it once in a worker thread at start-up (`warm_up`) and
decodes in a worker thread, so the event loop never waits on torch. Without torch or the weights
the live view shows the text only. Audio is decoded where the queue is read (`next`), so frames
keep their order across tier changes; a new call or a change of tier starts a fresh decoder.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from kadem.center.state import Report
from kadem.codecs import anlam

log = logging.getLogger("kadem.center")

QUEUE_MAX = 500  # about 30 s of tier-1 frames; older items are dropped when the view lags


class FrameDecoder(Protocol):
    def decode_frame(self, payload: bytes) -> bytes: ...


@dataclass(frozen=True)
class _Audio:
    call_id: str
    tier: int
    payload: bytes


def load_mimi_model() -> Any:
    """Mimi from the Hugging Face cache on CUDA when present, otherwise CPU (slow: off-loop)."""
    from kadem.codecs.neural import load_mimi

    return load_mimi()


def new_mimi_decoder(model: Any) -> FrameDecoder:
    """A decoder on the hub's one model; the model's stream state is cleared (one live call)."""
    from kadem.codecs.neural import MimiDecoder

    model.reset_streaming()
    return MimiDecoder(model=model)


class LiveHub:
    """Collects live-call output from `CenterState.live_sink` and fans it out to websockets."""

    def __init__(
        self,
        load_mimi: Callable[[], Any] = load_mimi_model,
        mimi_decoder: Callable[[Any], FrameDecoder] = new_mimi_decoder,
    ) -> None:
        self.queue: asyncio.Queue[str | _Audio] = asyncio.Queue(maxsize=QUEUE_MAX)
        self._load_mimi = load_mimi
        self._new_mimi_decoder = mimi_decoder
        self._mimi: asyncio.Future[Any] | None = None
        self._decoders: dict[str, tuple[int, FrameDecoder]] = {}  # call_id -> (tier, decoder)
        self._unavailable: set[tuple[str, int]] = set()

    def sink(self, report: Report, kind: str, tier: int, payload: bytes) -> None:
        if kind == "audio":
            self._put(_Audio(report.call_id, tier, payload))
        elif kind in ("intro", "utterance"):
            self._put(
                json.dumps(self._text_message(report, kind, tier, payload), ensure_ascii=False)
            )

    def warm_up(self) -> None:
        """Start loading Mimi in a worker thread; returns at once. Call from the event loop."""
        if self._mimi is None:
            self._mimi = asyncio.ensure_future(asyncio.to_thread(self._load_mimi))
            self._mimi.add_done_callback(_log_mimi_load)

    async def next(self) -> bytes | str:
        """The next item for the live view: PCM bytes or a JSON text message."""
        while True:
            item = await self.queue.get()
            if isinstance(item, str):
                return item
            pcm = await self._decode_audio(item)
            if pcm:
                return pcm

    def _put(self, item: str | _Audio) -> None:
        if self.queue.full():
            self.queue.get_nowait()
        self.queue.put_nowait(item)

    async def _decode_audio(self, audio: _Audio) -> bytes:
        held = self._decoders.get(audio.call_id)
        if held is not None and held[0] == audio.tier:
            decoder = held[1]
        else:
            new = await self._new_decoder(audio.call_id, audio.tier)
            if new is None:
                return b""
            decoder = new
            self._decoders[audio.call_id] = (audio.tier, decoder)
        try:
            if audio.tier == 2:
                return await asyncio.to_thread(decoder.decode_frame, audio.payload)
            return decoder.decode_frame(audio.payload)
        except Exception as exc:
            log.warning("cannot decode live audio on %s: %s", audio.call_id, exc)
            return b""

    async def _new_decoder(self, call_id: str, tier: int) -> FrameDecoder | None:
        if tier == 1:
            try:
                from kadem.codecs.opus import OpusDecoder

                return OpusDecoder()
            except Exception as exc:  # PyAV without libopus
                self._note_unavailable(call_id, tier, f"Opus çözücü açılamadı: {exc}")
                return None
        if tier == 2:
            self.warm_up()
            assert self._mimi is not None
            if not self._mimi.done():
                return None  # still loading: skip this frame, the text keeps flowing
            if self._mimi.cancelled() or self._mimi.exception() is not None:
                exc = None if self._mimi.cancelled() else self._mimi.exception()
                self._note_unavailable(call_id, tier, f"Mimi çözücü yüklenemedi: {exc}")
                return None
            try:
                return await asyncio.to_thread(self._new_mimi_decoder, self._mimi.result())
            except Exception as exc:
                self._note_unavailable(call_id, tier, f"Mimi çözücü açılamadı: {exc}")
                return None
        self._note_unavailable(call_id, tier, f"kademe {tier} ses taşımaz")
        return None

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


def _log_mimi_load(fut: asyncio.Future[Any]) -> None:
    if fut.cancelled():
        return
    exc = fut.exception()
    if exc is None:
        log.info("Mimi decoder ready for the live view")
    else:
        log.info("no Mimi on the center, tier 2 shows text only: %s", exc)
