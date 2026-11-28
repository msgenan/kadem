"""One synthetic caller of the load generator (contract section 7, admission in 4.2).

The top half is pure logic: scenario loading, the dial plan (tier order and redial counter),
AnlamPacket building and the summary. The bottom half is the relay I/O that drives one caller.
`torch`/`moshi` (tier 2) are only imported by `MimiPool`, and only when Kadem is on.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from kadem.codecs import anlam
from kadem.codecs.anlam import AnlamFields, Counts, Location
from kadem.codecs.fields import extract_counts, extract_hazards
from kadem.codecs.prosody import analyze
from kadem.edge.relay_client import RelayClient, RelayError, call_request, frame, hangup
from kadem.loadgen.recording import load_transcripts, text_for

log = logging.getLogger(__name__)

SAMPLE_RATE = 24_000
REDIAL_S = 5.0
MAX_TRIES = 6
HOLD_S = 30.0  # a real emergency call lasts minutes; audio clips are a few seconds
REPLY_TIMEOUT_S = 10.0
ACK_TIMEOUT_S = 5.0

# Seconds of audio in one frame payload and PCM bytes it consumes (contract section 3).
FRAME_S = {1: 0.06, 2: 0.32}
FRAME_PCM_BYTES = {1: 3 * 480 * 2, 2: 4 * 1920 * 2}


# --- pure logic -------------------------------------------------------------------------------


@dataclass(frozen=True)
class CallerSpec:
    id: str
    label: str
    lat: float
    lon: float
    text: str
    audio: str


def load_scenario(path: Path, transcripts: Path | None = None) -> list[CallerSpec]:
    """Callers from `data/scenario/callers.json`; `incident` is ground truth and never sent.

    With `transcripts` (data/scenario/transcripts.json, written by `record_scenario.py transcribe`)
    each caller's text is its Whisper transcript, falling back to the scripted `text`.
    """
    rows = json.loads(path.read_text(encoding="utf-8"))
    heard = load_transcripts(transcripts) if transcripts is not None else {}
    return [
        CallerSpec(
            id=str(r["id"]),
            label=str(r["label"]),
            lat=float(r["lat"]),
            lon=float(r["lon"]),
            text=text_for(str(r["id"]), str(r["text"]), heard),
            audio=str(r["audio"]),
        )
        for r in rows
    ]


def peer_name(link: str, caller_id: str) -> str:
    """Relay peer of one synthetic caller; unique per link so both modes can run at once."""
    return f"lg-{link}-{caller_id}"


def tier_order(kadem: bool, mimi: bool = True) -> tuple[int, ...]:
    """Kadem off only ever asks for tier 1; Kadem on steps down 1 -> 2 -> 3 (2 needs Mimi)."""
    if not kadem:
        return (1,)
    return (1, 2, 3) if mimi else (1, 3)


class DialPlan:
    """Which tier to request next and how long to wait, given the busy replies so far.

    One *try* is one pass over the tier order. When every tier of a try is busy, the caller
    redials after `redial_s`, at most `max_tries` tries in all.
    """

    def __init__(
        self,
        tiers: Sequence[int],
        *,
        max_tries: int = MAX_TRIES,
        redial_s: float = REDIAL_S,
    ) -> None:
        if not tiers:
            raise ValueError("tier order is empty")
        self.tiers = tuple(tiers)
        self.max_tries = max_tries
        self.redial_s = redial_s
        self.tries = 1
        self.busy = 0  # every call_busy reply
        self.busy_tries = 0  # tries that ended with no call at all (the caller hears busy)
        self._idx = 0

    @property
    def tier(self) -> int:
        return self.tiers[self._idx]

    def on_busy(self) -> float | None:
        """Record a busy reply; return the wait before the next request, or None to give up."""
        self.busy += 1
        if self._idx + 1 < len(self.tiers):
            self._idx += 1
            return 0.0
        self.busy_tries += 1
        if self.tries >= self.max_tries:
            return None
        self.tries += 1
        self._idx = 0
        return self.redial_s


def location_of(spec: CallerSpec) -> Location:
    return Location(lat_e5=round(spec.lat * 100_000), lon_e5=round(spec.lon * 100_000))


def counts_of(text: str) -> Counts:
    c = extract_counts(text)
    return Counts(
        people=c.people,
        injured=c.injured,
        trapped=c.trapped,
        hazards=c.hazards | extract_hazards(text),
    )


def intro_packet(spec: CallerSpec) -> bytes:
    """The 'ilk bilgi' sent the moment a Kadem call is accepted: location and counts only."""
    return anlam.encode(AnlamFields(location=location_of(spec), counts=counts_of(spec.text)))


def utterance_packet(spec: CallerSpec, audio: np.ndarray | None = None) -> bytes:
    """All sections from the pre-computed transcript; prosody only when the audio is known."""
    prosody = analyze(audio, SAMPLE_RATE, spec.text) if audio is not None and audio.size else None
    return anlam.encode(
        AnlamFields(
            location=location_of(spec),
            counts=counts_of(spec.text),
            prosody=prosody,
            text=spec.text,
        )
    )


def pad_pcm(pcm: bytes, block: int) -> bytes:
    """Pad s16le PCM with silence to a whole number of `block` bytes, so no tail is held back."""
    rest = len(pcm) % block
    return pcm if rest == 0 else pcm + bytes(block - rest)


@dataclass
class CallResult:
    caller_id: str
    tier: int | None = None  # accepted tier; None = never got through
    busy: int = 0
    busy_tries: int = 0
    tries: int = 0
    frames: int = 0
    delivered: int = 0
    dropped: int = 0
    error: str | None = None


def summarize(link: str, kadem: bool, results: Sequence[CallResult]) -> str:
    reached = [r for r in results if r.tier is not None]
    tiers = Counter(r.tier for r in reached)
    lines = [
        f"link={link}  Kadem={'açık' if kadem else 'kapalı'}  arayan={len(results)}  "
        f"ulaşan={len(reached)}  toplam busy={sum(r.busy for r in results)}",
        f"  meşgul duyulan deneme={sum(r.busy_tries for r in results)}  "
        f"vazgeçen={sum(1 for r in results if r.tier is None and r.error is None)}  "
        f"hata={sum(1 for r in results if r.error is not None)}",
        "  kademe: " + ", ".join(f"{t}={tiers.get(t, 0)}" for t in (1, 2, 3)),
        f"  frame={sum(r.frames for r in results)}  ulaştı={sum(r.delivered for r in results)}  "
        f"düştü={sum(r.dropped for r in results)}",
    ]
    return "\n".join(lines)


# --- audio ------------------------------------------------------------------------------------


def load_pcm(path: Path) -> bytes | None:
    """24 kHz mono s16le PCM of a caller's WAV, or None (with a warning) if it is unusable."""
    import soundfile as sf

    if not path.is_file():
        log.warning("audio %s missing; run scripts/make_placeholder_audio.py", path)
        return None
    audio, sr = sf.read(path, dtype="int16", always_2d=True)
    if sr != SAMPLE_RATE:
        log.warning("audio %s is %d Hz, expected %d; sending no audio", path, sr, SAMPLE_RATE)
        return None
    return np.ascontiguousarray(audio[:, 0]).astype("<i2").tobytes()


class MimiPool:
    """One Mimi model shared by all tier-2 callers; encodes one clip at a time under a lock."""

    def __init__(self) -> None:
        self._model: Any = None
        self._lock = asyncio.Lock()

    async def load(self) -> bool:
        if sys.platform == "win32":  # moshi's torch.compile needs Triton, which Windows lacks
            os.environ.setdefault("NO_TORCH_COMPILE", "1")
        try:
            from kadem.codecs.neural import load_mimi

            self._model = await asyncio.to_thread(load_mimi)
            await self.encode(bytes(FRAME_PCM_BYTES[2]))  # fail now, not in the middle of a call
        except Exception as exc:  # missing extras or weights: Kadem on runs without tier 2
            log.warning("Mimi unavailable (%s); Kadem on will skip tier 2", exc)
            return False
        return True

    async def encode(self, pcm: bytes) -> list[bytes]:
        async with self._lock:
            return await asyncio.to_thread(self._encode, pcm)

    def _encode(self, pcm: bytes) -> list[bytes]:
        from kadem.codecs.neural import MimiEncoder

        self._model.reset_streaming()
        enc = MimiEncoder(model=self._model)
        block = FRAME_PCM_BYTES[2]  # fixed chunks: same tensor shape every step (CUDA graphs)
        out: list[bytes] = []
        for i in range(0, len(pcm), block):
            out += enc.encode_frames(pcm[i : i + block])
        return out


def encode_opus(pcm: bytes) -> list[bytes]:
    """Tier-1 Opus frame payloads of a whole clip."""
    from kadem.codecs.opus import OpusEncoder

    return OpusEncoder().encode_frames(pad_pcm(pcm, FRAME_PCM_BYTES[1]))


# --- relay I/O --------------------------------------------------------------------------------


class _Session:
    """Routes relay messages: acks update counters, everything else is a control reply."""

    def __init__(self, client: RelayClient) -> None:
        self.client = client
        self.replies: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.pending: set[int] = set()
        self.settled = asyncio.Event()
        self.delivered = 0
        self.dropped = 0
        self.sent = 0
        self.remote_hangup = asyncio.Event()

    async def pump(self) -> None:
        async for msg in self.client.messages():
            kind = msg.get("type")
            if kind == "ack":
                seq = msg.get("seq")
                if seq in self.pending:
                    self.pending.discard(seq)
                    if msg.get("delivered"):
                        self.delivered += 1
                    else:
                        self.dropped += 1
                    if not self.pending:
                        self.settled.set()
            elif kind == "hangup":
                self.remote_hangup.set()
            else:
                await self.replies.put(msg)
        self.remote_hangup.set()
        await self.replies.put({"type": "closed"})

    async def reply_for(self, call_id: str) -> dict[str, Any]:
        while True:
            msg = await asyncio.wait_for(self.replies.get(), REPLY_TIMEOUT_S)
            if msg.get("type") == "closed" or msg.get("call_id") == call_id:
                return msg

    async def send_frame(
        self, call_id: str, seq: int, tier: int, kind: str, payload: bytes
    ) -> None:
        self.sent += 1
        self.pending.add(seq)
        self.settled.clear()
        await self.client.send(frame(call_id, seq, tier, kind, payload))


@dataclass
class RunConfig:
    relay_url: str
    link: str
    kadem: bool
    tiers: tuple[int, ...]
    hold_s: float = HOLD_S
    max_tries: int = MAX_TRIES
    redial_s: float = REDIAL_S
    to: str = "112"  # callee peer; "gw-b" with link "a-b" loads the gateway (contract 7, 8.3)


async def run_caller(
    spec: CallerSpec, cfg: RunConfig, start_delay: float = 0.0, mimi: MimiPool | None = None
) -> CallResult:
    await asyncio.sleep(start_delay)
    result = CallResult(spec.id)
    peer = peer_name(cfg.link, spec.id)
    try:
        client = await RelayClient.connect(cfg.relay_url, peer, cfg.link)
    except RelayError as exc:
        result.error = str(exc)
        log.warning("%s: %s", peer, exc)
        return result
    session = _Session(client)
    pump = asyncio.create_task(session.pump())
    plan = DialPlan(cfg.tiers, max_tries=cfg.max_tries, redial_s=cfg.redial_s)
    try:
        n = 0
        while True:
            n += 1
            call_id = f"{peer}-{n}"
            tier = plan.tier
            await client.send(
                call_request(call_id, tier, cfg.kadem, False, spec.id, spec.label, cfg.to)
            )
            reply = await session.reply_for(call_id)
            if reply.get("type") == "call_accepted":
                result.tier = int(reply["tier"])
                break
            if reply.get("type") != "call_busy":
                result.error = f"unexpected reply {reply.get('type')!r}"
                return result
            log.info("%s tier %d busy (%s)", call_id, tier, reply.get("reason"))
            wait = plan.on_busy()
            if wait is None:
                log.info("%s gives up after %d tries", peer, plan.tries)
                return result
            await asyncio.sleep(wait)
        log.info("%s accepted in tier %d", call_id, result.tier)
        await _talk(session, call_id, result.tier, spec, cfg, mimi)
        await client.send(hangup(call_id))
    except Exception as exc:  # one broken caller must not stop the other 39
        result.error = f"{type(exc).__name__}: {exc}"
        log.warning("%s: %s", peer, result.error)
    finally:
        result.busy, result.busy_tries, result.tries = plan.busy, plan.busy_tries, plan.tries
        result.frames, result.delivered, result.dropped = (
            session.sent,
            session.delivered,
            session.dropped,
        )
        pump.cancel()
        await client.close()
    return result


async def _talk(
    session: _Session,
    call_id: str,
    tier: int,
    spec: CallerSpec,
    cfg: RunConfig,
    mimi: MimiPool | None,
) -> None:
    loop = asyncio.get_running_loop()
    started = loop.time()
    seq = 0

    async def send(kind: str, payload: bytes) -> None:
        nonlocal seq
        seq += 1
        await session.send_frame(call_id, seq, tier, kind, payload)

    if cfg.kadem:
        await send("intro", intro_packet(spec))
    pcm = load_pcm(Path(spec.audio)) if tier in FRAME_S else None
    if pcm is not None:
        if tier == 2 and mimi is not None:
            payloads = await mimi.encode(pad_pcm(pcm, FRAME_PCM_BYTES[2]))
        else:
            payloads = encode_opus(pcm)
        next_t = loop.time()
        for payload in payloads:
            if session.remote_hangup.is_set():
                break
            await send("audio", payload)
            next_t += FRAME_S[tier]
            await asyncio.sleep(max(0.0, next_t - loop.time()))
    if cfg.kadem:
        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0 if pcm else None
        await send("utterance", utterance_packet(spec, audio))
    try:
        await asyncio.wait_for(session.settled.wait(), ACK_TIMEOUT_S)
    except TimeoutError:
        log.info("%s: %d frames unacked", call_id, len(session.pending))
    if tier in FRAME_S:  # tiers 1 and 2 hold their reservation like a real call
        rest = cfg.hold_s - (loop.time() - started)
        if rest > 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(session.remote_hangup.wait(), rest)
