"""Caller app (contract sections 2-5): browser bridge, push-to-talk, tiers and the text channel.

The browser sends PCM s16le mono 24 kHz in 20 ms chunks (binary WebSocket messages)
while push-to-talk is held, plus JSON control messages:

    {"type":"call","kadem":true}     dial 112 (Kadem off: tier 1; on: tier 1 or the picked tier)
    {"type":"tier","tier":3}         pick a tier by hand (turns automatic selection off)
    {"type":"auto"}                  let the edge pick the tier (the default)
    {"type":"ptt","down":true}       push-to-talk pressed / released
    {"type":"hangup"}

With Kadem on, every push-to-talk utterance is also transcribed locally and sent as an
`utterance` AnlamPacket, and an `intro` packet goes out when the call is accepted (contract 3, 5).
Tier 1 sends Opus, tier 2 Mimi, tier 3 no audio at all, only the text packets.

Every frame's ack feeds `measure.LinkMeter` (goodput, loss, one-way delay). With Kadem on and the
tier on automatic, `tier_select.TierSelector` steps the call down as soon as the link turns bad and
back up slowly once it is good again (contract 4.2-4.3); a dial that finds the line full is retried
one tier lower, so a Kadem call is never "busy".

The edge answers with `{"type":"status", ...}` JSON after every change and four times a second
during a call (with the measurement, for the page's graph), and forwards any audio
the callee sends back as binary PCM in the same format, for playback. Its `warm` field is
warming | ready | failed: whether Whisper and Mimi have run once since start-up.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import asdict, dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, Protocol

from fastapi import FastAPI, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from kadem.codecs.anlam import Location
from kadem.codecs.neural import PAYLOAD_BYTES_PCM, MimiEncoder, load_mimi
from kadem.codecs.opus import PACKET_BYTES_PCM, PACKETS_PER_FRAME, OpusDecoder, OpusEncoder
from kadem.edge import relay_client as rc
from kadem.edge.meaning import TextChannel, caller_location, intro_packet
from kadem.edge.measure import LinkMeter
from kadem.edge.tier_select import SelectConfig, TierSelector, verdict

log = logging.getLogger("kadem.edge")

WEB_DIR = Path(__file__).resolve().parents[3] / "web" / "caller"
FRAME_PCM_BYTES = PACKET_BYTES_PCM * PACKETS_PER_FRAME  # 60 ms of PCM per tier-1 frame
TIER_FRAME_PCM = {1: FRAME_PCM_BYTES, 2: PAYLOAD_BYTES_PCM}  # PCM bytes behind one audio frame
TIERS = (1, 2, 3)
LIVE_LABEL = "Canlı arayan"
TEXT_DRAIN_S = 15.0  # on hangup, wait this long for utterances still being transcribed
ACK_DRAIN_S = 3.0  # then this long for acks: queue_ms_max (1.5 s) + latency, with margin
TICK_S = 0.25  # measurement, tier decision and status push during a call
SHOW_WINDOW_MS = 2000  # the page shows the last 2 s of acks

SendJson = Callable[[dict[str, Any]], Awaitable[None]]
SendBytes = Callable[[bytes], Awaitable[None]]


class AudioEncoder(Protocol):
    def encode_frames(self, pcm: bytes) -> list[bytes]: ...


@cache
def _mimi_model() -> Any:
    return load_mimi()  # one model for the process; each call gets its own streaming encoder


def _warm_mimi() -> None:
    """Load Mimi and encode 320 ms of silence once, so the first real encode is not slow (#63)."""
    MimiEncoder(model=_mimi_model()).encode_frames(bytes(PAYLOAD_BYTES_PCM))


class Warmup:
    """Start-up model warm-up shared by every page; `state` is warming | ready | failed.

    Pages get it as `warm` in their status, and a fresh status once it is done, so the caller page
    can say "Hazırlanıyor" until Whisper and Mimi have run once. Without warm-up it starts ready.
    """

    def __init__(self, enabled: bool) -> None:
        self.state = "warming" if enabled else "ready"
        self.done = asyncio.Event()
        if not enabled:
            self.done.set()

    def finish(self, state: str) -> None:
        self.state = state
        self.done.set()


def default_encoder(tier: int) -> AudioEncoder:
    """Tier 1 Opus, tier 2 Mimi (loads torch and the model on first use, slow: call off-loop)."""
    return OpusEncoder() if tier == 1 else MimiEncoder(model=_mimi_model())


@dataclass
class CallState:
    """What the caller page shows. `state` is idle | calling | connected | busy | ended | error.

    `auto` lets the edge pick the tier; `pick` is the tier asked for (by hand: kept across calls),
    `tier` the one the relay granted. `note` explains a refused tier change or a codec that could
    not be loaded. `meas` is the last 2 s of acks (`measure.Sample.as_dict`), `verdict` the
    selector's reading of the link.
    """

    state: str = "idle"
    relay: bool = False
    call_id: str | None = None
    tier: int = 1
    pick: int = 1
    auto: bool = True
    kadem: bool = False
    ptt: bool = False
    seq: int = 0
    frames_sent: int = 0
    bytes_sent: int = 0
    text_bytes: int = 0
    delivered: int = 0
    dropped: int = 0
    reason: str | None = None
    note: str | None = None
    loading: bool = False
    transcribing: int = 0
    utterances: int = 0
    last_kind: str | None = None
    last_bytes: int = 0
    last_text: str = ""
    meas: dict[str, Any] = field(default_factory=dict)
    verdict: str | None = None

    def start(self, call_id: str, kadem: bool, tier: int = 1) -> None:
        self.state, self.call_id, self.kadem, self.tier = "calling", call_id, kadem, tier
        self.ptt = False
        self.seq = self.frames_sent = self.bytes_sent = self.delivered = self.dropped = 0
        self.text_bytes = self.transcribing = self.utterances = self.last_bytes = 0
        self.reason = self.note = self.last_kind = self.verdict = None
        self.last_text = ""
        self.meas = {}

    def next_seq(self) -> int:
        self.seq += 1
        return self.seq

    def count_sent(self, payload: bytes) -> None:
        self.frames_sent += 1
        self.bytes_sent += len(payload)  # contract section 3: payload bytes only

    def count_text(self, kind: str, payload: bytes, text: str = "") -> None:
        self.count_sent(payload)
        self.text_bytes += len(payload)
        self.last_kind, self.last_bytes = kind, len(payload)
        if kind == "utterance":
            self.utterances += 1
            self.last_text = text

    def on_relay(self, msg: dict[str, Any]) -> bool:
        """Apply one relay message for the current call; return True if the state changed."""
        if msg.get("call_id") != self.call_id or self.call_id is None:
            return False
        kind = msg.get("type")
        if kind == "call_accepted" and self.state == "calling":
            self.state, self.tier = "connected", int(msg.get("tier", self.tier))
        elif kind == "call_busy" and self.state == "calling":
            self.state, self.reason = "busy", msg.get("reason")
        elif kind == "tier_accepted":
            self.tier, self.note = int(msg.get("tier", self.tier)), None
        elif kind == "tier_busy":
            self.pick, self.note = self.tier, f"tier_busy:{msg.get('reason')}"
        elif kind == "hangup" and self.state in ("calling", "connected"):
            self.state, self.ptt, self.reason = "ended", False, "remote_hangup"
        elif kind == "ack":
            if msg.get("delivered"):
                self.delivered += 1
            else:
                self.dropped += 1
        else:
            return False
        return True

    def to_message(self) -> dict[str, Any]:
        return {"type": "status", **asdict(self)}


def new_call_id(peer: str) -> str:
    return f"{peer}-{time.strftime('%H%M%S')}"


class EdgeSession:
    """One browser page: its relay peer connection, current call, encoders and text channel."""

    def __init__(
        self,
        send_json: SendJson,
        send_bytes: SendBytes,
        relay_url: str,
        peer: str = "mac",
        link: str = "main",
        text: TextChannel | None = None,
        make_encoder: Callable[[int], AudioEncoder] = default_encoder,
        location: Location | None = None,
        select: SelectConfig | None = None,
        warm: Warmup | None = None,
    ) -> None:
        self._send_json = send_json
        self._send_bytes = send_bytes
        self._relay_url = relay_url
        self.peer = peer
        self.link = link
        self.call = CallState()
        self._client: rc.RelayClient | None = None
        self._reader: asyncio.Task[None] | None = None
        self._text = text or TextChannel()
        self._make_encoder = make_encoder
        self._location = location or caller_location()
        self._encoders: dict[int, AudioEncoder] = {}  # per call, created on demand
        self._decoder: OpusDecoder | None = None
        self._pending_pcm = 0  # PCM bytes fed to the encoder that have not left as a frame yet
        self._utterance = bytearray()  # PCM of the push-to-talk press in progress (Kadem on)
        self._text_tasks: set[asyncio.Task[None]] = set()
        self._select = select
        self._meter = LinkMeter()
        self._selector = TierSelector(cfg=select)
        self._ticker: asyncio.Task[None] | None = None
        self._warm = warm or Warmup(enabled=False)

    async def push_status(self) -> None:
        monitor = f"{rc.peer_endpoint(self._relay_url).removesuffix('/ws/peer')}/ws/monitor"
        extra = {"link": self.link, "monitor": monitor, "warm": self._warm.state}
        await self._send_json({**self.call.to_message(), **extra})

    async def connect_relay(self) -> bool:
        if self._client is not None:
            return True
        try:
            self._client = await rc.RelayClient.connect(self._relay_url, self.peer, self.link)
        except rc.RelayError as exc:
            log.warning("%s", exc)
            self.call.relay, self.call.state, self.call.reason = False, "error", str(exc)
            await self.push_status()
            return False
        self.call.relay = True
        if self.call.state == "error":
            self.call.state, self.call.reason = "idle", None
        self._reader = asyncio.create_task(self._read_relay(self._client))
        await self.push_status()
        return True

    async def _read_relay(self, client: rc.RelayClient) -> None:
        async for msg in client.messages():
            mine = msg.get("call_id") == self.call.call_id
            if msg.get("type") == "frame" and mine:
                await self._play_incoming(msg)
                continue
            kind = msg.get("type")
            if kind == "ack" and mine:
                delivered, t_deliver = bool(msg.get("delivered")), int(msg.get("t_deliver_ms", 0))
                self._meter.acked(int(msg.get("seq", -1)), delivered, t_deliver, rc.epoch_ms())
            if kind == "tier_accepted" and mine:
                await self._flush()  # the old tier's last partial frame leaves on the old tier
                self._pending_pcm = 0
                self._selector.accepted(int(msg.get("tier", self.call.tier)), rc.epoch_ms())
            if kind == "call_busy" and mine and await self._redial_lower(msg):
                continue
            accepted = kind == "call_accepted" and self.call.state == "calling"
            if self.call.on_relay(msg):
                if kind == "tier_busy" and mine:
                    await self._tier_refused(int(msg.get("tier", 0)))
                await self.push_status()
                if accepted and mine and self.call.state == "connected" and self.call.kadem:
                    await self._send_text("intro", intro_packet(self._location))
        # The relay went away: any call on it is gone too.
        self._client, self._reader = None, None
        self.call.relay = False
        if self.call.state in ("calling", "connected"):
            self.call.state, self.call.ptt = "error", False
        self.call.reason = "relay_closed"
        await self.push_status()

    async def _play_incoming(self, msg: dict[str, Any]) -> None:
        """Reverse direction: decode tier-1 audio from the callee and hand it to the browser."""
        if msg.get("kind") != "audio" or msg.get("tier") != 1:
            return
        if self._decoder is None:
            self._decoder = OpusDecoder()
        try:
            pcm = self._decoder.decode_frame(rc.frame_payload(msg))
        except ValueError as exc:
            log.warning("bad incoming frame on %s: %s", self.call.call_id, exc)
            return
        await self._send_bytes(pcm)

    async def handle_text(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "call":
            await self._dial(bool(msg.get("kadem", False)))
        elif kind == "tier":
            await self._pick_tier(int(msg.get("tier", 0)))
        elif kind == "auto":
            await self._set_auto()
        elif kind == "ptt":
            await self._ptt(bool(msg.get("down", False)))
        elif kind == "hangup":
            await self._hangup()
        else:
            log.warning("unknown browser message %r", kind)

    async def handle_pcm(self, pcm: bytes) -> None:
        if not (self.call.ptt and self.call.state == "connected"):
            return
        if self.call.kadem:
            self._utterance += pcm
        encoder = self._encoders.get(self.call.tier)
        if encoder is None:  # tier 3: no audio leaves the phone
            return
        self._pending_pcm += len(pcm)
        await self._send_frames(encoder.encode_frames(pcm))

    async def _send_frames(self, payloads: list[bytes]) -> None:
        if not payloads or self._client is None or self.call.call_id is None:
            return
        for payload in payloads:
            self._pending_pcm -= TIER_FRAME_PCM[self.call.tier]
            await self._send_frame("audio", payload)
            self.call.count_sent(payload)
        await self.push_status()

    async def _send_frame(self, kind: str, payload: bytes) -> None:
        assert self._client is not None and self.call.call_id is not None
        seq, now = self.call.next_seq(), rc.epoch_ms()
        msg = rc.frame(self.call.call_id, seq, self.call.tier, kind, payload, t_send_ms=now)
        self._meter.sent(seq, now, len(payload))
        await self._client.send(msg)

    async def _flush(self) -> None:
        """Pad the last partial frame with silence so the end of an utterance is not lost."""
        encoder = self._encoders.get(self.call.tier)
        if encoder is None or self._pending_pcm <= 0:
            return
        pad = TIER_FRAME_PCM[self.call.tier] - self._pending_pcm  # pending is below one frame
        self._pending_pcm += pad
        await self._send_frames(encoder.encode_frames(bytes(pad)))

    async def _ensure_encoder(self, tier: int) -> bool:
        """Build the tier's encoder off the event loop (Mimi takes seconds); False on failure."""
        if tier == 3 or tier in self._encoders:
            return True
        self.call.loading = True
        await self.push_status()
        try:
            self._encoders[tier] = await asyncio.to_thread(self._make_encoder, tier)
        except Exception as exc:  # missing extras or model files: say so, keep the call
            log.warning("cannot load the tier-%d codec: %s", tier, exc)
            self.call.note = f"codec_unavailable:{tier}"
            return False
        finally:
            self.call.loading = False
        return True

    async def _pick_tier(self, tier: int) -> None:
        """A tier picked by hand: automatic selection stays off until `auto` is sent."""
        if tier not in TIERS:
            return
        self.call.note, self.call.auto = None, False
        in_call = self.call.state in ("calling", "connected")
        if not in_call:
            self.call.pick = tier
        elif self.call.state == "connected" and self.call.kadem and tier != self.call.tier:
            await self._change_tier(tier)
        await self.push_status()

    async def _set_auto(self) -> None:
        self.call.auto, self.call.note = True, None
        if self.call.state not in ("calling", "connected"):
            self.call.pick = 1
        self._selector = TierSelector(self.call.tier, rc.epoch_ms(), self._select)
        await self.push_status()

    async def _change_tier(self, tier: int) -> bool:
        """Ask the relay for `tier`; False if its codec cannot be loaded (the call stays)."""
        self.call.pick = tier
        if not await self._ensure_encoder(tier):
            self.call.pick = self.call.tier
            return False
        if self._client is not None and self.call.call_id is not None:
            await self._client.send(rc.tier_change(self.call.call_id, tier))
        return True

    async def _ask_tier(self, tier: int | None) -> None:
        """Automatic: ask for the selector's tier; a codec that will not load counts as refused."""
        while tier is not None and not await self._change_tier(tier):
            tier = self._selector.busy(tier, rc.epoch_ms())

    async def _tier_refused(self, tier: int) -> None:
        if self.call.kadem and self.call.auto and self.call.state == "connected":
            await self._ask_tier(self._selector.busy(tier, rc.epoch_ms()))
            await self.push_status()

    async def _redial_lower(self, msg: dict[str, Any]) -> bool:
        """Kadem on, automatic: a full line is not busy, the same call asks again one tier lower."""
        call = self.call
        tier = int(msg.get("tier", call.tier))
        if not (call.state == "calling" and call.kadem and call.auto and tier < TIERS[-1]):
            return False
        if msg.get("reason") != "no_capacity" or self._client is None or call.call_id is None:
            return False
        lower = tier + 1
        if not await self._ensure_encoder(lower):
            lower = TIERS[-1]
        call.tier = call.pick = lower
        self._selector = TierSelector(lower, rc.epoch_ms(), self._select)
        req = rc.call_request(call.call_id, lower, True, True, self.peer, LIVE_LABEL)
        await self._client.send(req)
        await self.push_status()
        return True

    async def _tick(self) -> None:
        """Four times a second during a call: measure, let the selector decide, update the page."""
        while True:
            await asyncio.sleep(TICK_S)
            if self.call.state != "connected":
                continue
            try:
                await self._tick_once()
            except Exception as exc:  # e.g. the relay closing mid-send: keep the loop alive
                log.warning("tier tick failed: %s", exc)

    async def _tick_once(self) -> None:
        call, sel, now = self.call, self._selector, rc.epoch_ms()
        call.meas = self._meter.sample(now, window_ms=SHOW_WINDOW_MS).as_dict()
        sample = self._meter.sample(now, sel.changed_ms, sel.window_ms)
        if call.kadem and call.auto and not call.loading:
            await self._ask_tier(sel.decide(sample, now))
        call.verdict = verdict(sample, sel.cfg)  # also shown with Kadem off or by hand
        await self.push_status()

    async def _dial(self, kadem: bool) -> None:
        if self.call.state in ("calling", "connected"):
            return
        if not await self.connect_relay() or self._client is None:
            return
        self._encoders, self._decoder, self._pending_pcm = {}, None, 0
        self._utterance.clear()
        if self._ticker is None:
            self._ticker = asyncio.create_task(self._tick())
        tier = 1 if not kadem or self.call.auto else self.call.pick
        if not await self._ensure_encoder(tier):
            tier = self.call.pick = 1  # e.g. Mimi missing: dial in tier 1 rather than not at all
            await self._ensure_encoder(1)
        note = self.call.note
        self.call.start(new_call_id(self.peer), kadem, tier)
        self.call.note = note
        self._meter, self._selector = LinkMeter(), TierSelector(tier, rc.epoch_ms(), self._select)
        assert self.call.call_id is not None
        req = rc.call_request(self.call.call_id, tier, kadem, True, self.peer, LIVE_LABEL)
        await self._client.send(req)
        await self.push_status()

    async def _ptt(self, down: bool) -> None:
        if self.call.state != "connected":
            return
        if not down:
            await self._flush()
            self._finish_utterance()
        self.call.ptt = down
        await self.push_status()

    # --- text side channel (Kadem on) --------------------------------------------------------

    async def _send_text(self, kind: str, payload: bytes, text: str = "") -> None:
        if self._client is None or self.call.call_id is None:
            return
        await self._send_frame(kind, payload)
        self.call.count_text(kind, payload, text)
        await self.push_status()

    def _finish_utterance(self) -> None:
        """Hand the released push-to-talk audio to the transcriber; the packet follows later."""
        pcm = bytes(self._utterance)
        self._utterance.clear()
        if not pcm or self.call.call_id is None:
            return
        self.call.transcribing += 1
        task = asyncio.create_task(self._send_utterance(self.call.call_id, pcm))
        self._text_tasks.add(task)
        task.add_done_callback(self._text_tasks.discard)

    async def _send_utterance(self, call_id: str, pcm: bytes) -> None:
        try:
            utt = await self._text.utterance(pcm, self._location)
        finally:
            if self.call.call_id == call_id:
                self.call.transcribing = max(0, self.call.transcribing - 1)
        if self.call.call_id != call_id or self.call.state != "connected":
            return  # the call ended while Whisper was busy
        if utt is None:
            await self.push_status()
            return
        log.info("utterance %d B, %.1f s speech: %s", len(utt.payload), utt.speech_s, utt.text)
        await self._send_text("utterance", utt.payload, utt.text)

    async def _hangup(self) -> None:
        if self.call.state not in ("calling", "connected") or self.call.call_id is None:
            return
        await self._flush()
        if self.call.ptt:
            self._finish_utterance()
        if self._text_tasks:  # let the last utterance packets leave before the call does
            await asyncio.wait(set(self._text_tasks), timeout=TEXT_DRAIN_S)
        await self._await_acks()
        if self.call.state not in ("calling", "connected"):
            return  # the callee hung up meanwhile
        if self._client is not None:
            await self._client.send(rc.hangup(self.call.call_id))
        self.call.state, self.call.ptt, self.call.reason = "ended", False, None
        await self.push_status()

    async def _await_acks(self) -> None:
        """Wait until the relay settled every frame: it ends a call at once on hangup and drops
        frames still in its queue or latency, so the last utterance would never arrive."""
        call = self.call
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(ACK_DRAIN_S):
                while (
                    call.delivered + call.dropped < call.frames_sent
                    and self._client is not None
                    and call.state in ("calling", "connected")
                ):
                    await asyncio.sleep(0.02)

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self._hangup()
        for task in list(self._text_tasks):
            task.cancel()
        if self._ticker is not None:
            self._ticker.cancel()
            self._ticker = None
        if self._reader is not None:
            self._reader.cancel()
        if self._client is not None:
            await self._client.close()
        self._client = self._reader = None


def create_app(
    relay_url: str | None = None,
    peer: str = "mac",
    link: str = "main",
    text: TextChannel | None = None,
    warm_up: bool = False,
) -> FastAPI:
    """`warm_up` runs Whisper and Mimi once at start-up (the real app); tests leave it off."""
    url = relay_url or rc.relay_url()
    channel = text or TextChannel()  # one Whisper for every page
    warm = Warmup(enabled=warm_up)

    async def warm_models() -> None:
        await channel.warm_up()
        try:  # tier 2 is picked by hand on stage: do not make the first switch wait for Mimi
            await asyncio.to_thread(_warm_mimi)
        except Exception as exc:
            log.warning("Mimi not loaded at start-up (tier 2 will try again): %s", exc)
            warm.finish("failed")
            return
        log.info("models warm")
        warm.finish("ready")

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(warm_models()) if warm_up else None
        try:
            yield
        finally:
            if task is not None:
                task.cancel()

    app = FastAPI(title="Kadem edge", lifespan=lifespan)

    @app.get("/")
    async def caller_page() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    @app.websocket("/ws/caller")
    async def caller_ws(ws: WebSocket) -> None:
        await ws.accept()
        lock = asyncio.Lock()

        async def send_json(msg: dict[str, Any]) -> None:
            async with lock:
                await ws.send_text(json.dumps(msg))

        async def send_bytes(data: bytes) -> None:
            async with lock:
                await ws.send_bytes(data)

        session = EdgeSession(send_json, send_bytes, url, peer, link, text=channel, warm=warm)
        await session.connect_relay()

        async def say_when_warm() -> None:
            await warm.done.wait()
            with contextlib.suppress(Exception):  # the page may be gone by then
                await session.push_status()

        warm_note = None if warm.done.is_set() else asyncio.create_task(say_when_warm())
        try:
            while True:
                event = await ws.receive()
                if event["type"] == "websocket.disconnect":
                    break
                if event.get("bytes") is not None:
                    await session.handle_pcm(event["bytes"])
                elif event.get("text") is not None:
                    try:
                        await session.handle_text(json.loads(event["text"]))
                    except (ValueError, AttributeError) as exc:
                        log.warning("bad browser message: %s", exc)
        finally:
            if warm_note is not None:
                warm_note.cancel()
            await session.close()

    return app
