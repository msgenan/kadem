"""Gateway process (contract 8): phone legs in, pairs of relay legs out, metrics 4 times a second.

One `Gateway` is one relay peer `gw-<name>` whose `hello` link is its outbound direction
(`<name>-<far>`). It glues the pieces together and holds no rules of its own:

- **Phones** come from the AudioSocket server (`audiosocket.serve`) or any other `PhoneLeg`
  (`handle_phone`). Each phone gets one `EchoGate`, shared by its sender and receiver, so the far
  side's TTS is not cut and sent back. The phone hears a soft ringback until the far side plays.
- **Pairing** (`pairing.py`) turns phones and relay calls into actions; `_apply` carries them out:
  `Dial` / `Answer` start a `SenderLeg`, `Answer` / `Listen` start a `Receiver`, `End` stops both
  and hangs up the phone and the inbound leg.
- **Binary frames** (contract 4.3): `hello` says `"binary":true`; when `welcome` agrees, each
  sender leg writes its frames as binary messages once its call has a `leg`, and an incoming
  binary frame goes to the inbound leg whose `call_incoming` gave that `leg`. Without it in
  `welcome` everything stays JSON.
- **Relay messages** go to the leg with that `call_id`. A `hangup` (or busy, or an error) that ends
  an outbound leg is reported as `out_ended`: the far gateway hangs up our outbound leg when its
  phone hangs up, and `Pairing.in_hangup` only knows inbound legs.
- **Seal** (contract 8.4): given `seal_key` (the master key, read once at start from
  `KADEM_GATEWAY_KEY` by `seal.startup_key`), every sender leg seals and every receiver opens the
  frame payloads; both gateways of a pair need the same key. Without a key frames go unsealed.
- **Opening announcement**: with a seal key and a speaker, each phone hears `ANNOUNCEMENT`
  (Piper, rendered once) when its pair starts playing, before the far side's audio; it is queued
  as TTS speech, so the echo gate keeps it out of the sender. Without a key there is no
  announcement, because the line is not sealed.
- **Warm-up** before the AudioSocket port opens: Whisper, every Mimi model of the pool (one encode
  and decode each, a cold model cuts the start of the first utterance) and Piper, so the first
  call does not wait for model loads.

Logs carry call ids, tiers and sizes only, never text or phone numbers (contract 8.3).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from websockets.exceptions import ConnectionClosed

from kadem.codecs.audio import SAMPLE_RATE as TTS_SAMPLE_RATE
from kadem.codecs.audio import resample, to_float, to_int16
from kadem.codecs.telephony import PHONE_SAMPLE_RATE
from kadem.edge import relay_client as rc
from kadem.edge.meaning import TextChannel
from kadem.edge.tier_select import SelectConfig
from kadem.gateway import audiosocket
from kadem.gateway import frames as binframes
from kadem.gateway.leg import FRAME_BYTES, FRAME_MS, PhoneLeg
from kadem.gateway.mimi_pool import MimiPool
from kadem.gateway.pairing import (
    Action,
    Answer,
    Dial,
    End,
    HangupPhone,
    Listen,
    Pairing,
    Reject,
    Route,
    Sink,
)
from kadem.gateway.receiver import Receiver, Voice
from kadem.gateway.segmenter import EchoGate
from kadem.gateway.sender import SenderLeg

log = logging.getLogger("kadem.gateway")

METRICS_S = 0.25  # contract 4.5: 4 times a second
RECONNECT_S = 2.0  # back-off before dialling the relay again
FRAME_S = FRAME_MS / 1000
TONE_HZ = 450.0  # Turkish ringback and busy tones
TONE_DBFS = -20.0  # soft
RINGBACK = (1.0, 4.0)  # seconds on, off
BUSY = (0.5, 0.5)
SHUTDOWN_S = 2.0  # on exit, how long ending pairs get to send their last packets and hang up
BUSY_S = 3.0  # how long a busy phone hears the busy tone before it is hung up
ANNOUNCEMENT = "Bu görüşme Kadem üzerinden, şifreli hatla iletiliyor."  # owner approved (#132)


def tone(on_s: float, off_s: float, hz: float = TONE_HZ, dbfs: float = TONE_DBFS) -> bytes:
    """One period of a call-progress tone: `on_s` of sine then `off_s` of silence, 8 kHz s16le."""
    t = np.arange(round(on_s * PHONE_SAMPLE_RATE)) / PHONE_SAMPLE_RATE
    peak = 32767 * 10 ** (dbfs / 20) * np.sqrt(2)  # sine rms = peak / sqrt(2)
    on = (peak * np.sin(2 * np.pi * hz * t)).astype("<i2").tobytes()
    return on + bytes(round(off_s * PHONE_SAMPLE_RATE) * 2)


async def play_paced(leg: PhoneLeg, pcm: bytes, *, loop_forever: bool = False) -> None:
    """Write `pcm` to the leg one 20 ms frame every 20 ms, so little is queued in it when the
    caller should hear something else (the leg's own buffer cannot be cleared)."""
    loop = asyncio.get_running_loop()
    due = loop.time()
    while True:
        for i in range(0, len(pcm), FRAME_BYTES):
            await leg.play(pcm[i : i + FRAME_BYTES])
            due += FRAME_S
            await asyncio.sleep(max(0.0, due - loop.time()))
        if not loop_forever:
            return


@dataclass(frozen=True)
class GatewayConfig:
    name: str  # "a": relay peer `gw-a`, outbound link `a-b`
    far: str  # "b"
    route: Route
    kadem: bool = True
    live: bool = True
    relay_url: str = field(default_factory=rc.relay_url)
    audio_port: int = field(default_factory=audiosocket.audio_port)
    mimi_streams: int = 2  # one encoder + one decoder: one call at a time in tier 2


@dataclass
class Phone:
    leg: PhoneLeg
    gate: EchoGate = field(default_factory=EchoGate)
    sender: SenderLeg | None = None
    tone: asyncio.Task[None] | None = None

    def stop_tone(self) -> None:
        if self.tone is not None:
            self.tone.cancel()
            self.tone = None


@dataclass
class Inbound:
    """An inbound leg played into a phone."""

    call_id: str
    pair: str
    direction: str
    receiver: Receiver
    task: asyncio.Task[None]
    tier: int = 1


class Gateway:
    """One gateway: relay peer, phone legs, pairs. `run` serves until cancelled."""

    def __init__(
        self,
        cfg: GatewayConfig,
        *,
        text: TextChannel | None = None,
        speaker: Voice | None = None,
        mimi: MimiPool | None = None,
        select: SelectConfig | None = None,
        clock: Callable[[], float] = time.monotonic,
        seal_key: bytes | None = None,
    ) -> None:
        self.cfg = cfg
        self.seal_key = seal_key
        self.peer = f"gw-{cfg.name}"
        self.far_peer = f"gw-{cfg.far}"
        self.pairing = Pairing(cfg.name, cfg.far, cfg.route, kadem=cfg.kadem, live=cfg.live)
        self.text = text if text is not None else TextChannel(sample_rate=PHONE_SAMPLE_RATE)
        self.speaker = speaker
        self.mimi = mimi
        self.select = select
        self.clock = clock
        self.phones: dict[str, Phone] = {}
        self.senders: dict[str, SenderLeg] = {}  # outbound call_id -> leg
        self.inbound: dict[str, Inbound] = {}  # inbound call_id -> leg played into a phone
        self.sunk: dict[str, int] = {}  # inbound call_id -> frames dropped (load generator)
        self.legs: dict[int, str] = {}  # binary-frame short id -> inbound call_id (4.2)
        self.connected = asyncio.Event()
        self._announcement: bytes | None = None  # 8 kHz PCM, rendered once
        self._client: rc.RelayClient | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._ending: set[asyncio.Task[Any]] = set()  # the `_end` tasks among `_tasks`

    # --- process -------------------------------------------------------------------------------

    async def run(self, *, warm: bool = True, serve_phones: bool = True) -> None:
        """Warm the models, connect to the relay, then take phone calls until cancelled."""
        if warm:
            await self.warm_up()
        relay = asyncio.create_task(self._relay_loop())
        ticker = asyncio.create_task(self._tick_loop())
        server: asyncio.Server | None = None
        try:
            if serve_phones:
                server = await audiosocket.serve(self.handle_phone, port=self.cfg.audio_port)
                log.info("%s: phones on 127.0.0.1:%d", self.peer, self.cfg.audio_port)
            await asyncio.Future()  # until cancelled
        finally:
            if server is not None:
                server.close()
            ticker.cancel()
            await self.shutdown()  # the relay stays up while the ending pairs send their rest
            relay.cancel()

    async def warm_up(self) -> None:
        """Load Whisper, the Mimi models and Piper now, not during the first call."""
        started = time.monotonic()
        await self.text.warm_up()
        if self.mimi is not None:
            try:
                await asyncio.to_thread(_warm_mimi, self.mimi)
            except Exception as exc:  # no model extras: tier 2 is skipped, the rest works
                log.warning("Mimi not warmed (tier 2 will be skipped): %s", exc)
        if self.speaker is not None:
            try:
                if self._announces:
                    await self._render_announcement()
                else:
                    await asyncio.to_thread(self.speaker.speak, "Merhaba.")
            except Exception as exc:
                log.warning("Piper not warmed (tier 3 will not be spoken): %s", exc)
        log.info("%s: models warm in %.1f s", self.peer, time.monotonic() - started)

    async def shutdown(self) -> None:
        """End every pair; give their `_end`s up to `SHUTDOWN_S` to send the rest, then cancel."""
        await self._apply(self.pairing.reset())
        if self._ending:
            await asyncio.wait(set(self._ending), timeout=SHUTDOWN_S)
        for phone in list(self.phones.values()):
            phone.stop_tone()
            with contextlib.suppress(Exception):
                await phone.leg.hangup()
        for task in list(self._tasks):
            task.cancel()
        if self._client is not None:
            with contextlib.suppress(Exception):
                await self._client.close()

    def _spawn(self, coro: Awaitable[Any], name: str) -> asyncio.Task[Any]:
        async def guarded() -> None:
            try:
                await coro
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s: %s failed", self.peer, name)

        task = asyncio.create_task(guarded(), name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # --- relay ---------------------------------------------------------------------------------

    async def send(self, msg: dict[str, Any]) -> None:
        """One message to the relay; dropped while it is down (the reconnect ends every pair)."""
        client = self._client
        if client is None:
            log.debug("%s: relay down, %s dropped", self.peer, msg.get("type"))
            return
        try:
            await client.send(msg)
        except ConnectionClosed:
            log.debug("%s: relay closed, %s dropped", self.peer, msg.get("type"))

    async def send_bytes(self, data: bytes) -> None:
        """One binary frame to the relay; dropped while it is down, like `send`."""
        client = self._client
        if client is None:
            return
        try:
            await client.send_bytes(data)
        except ConnectionClosed:
            log.debug("%s: relay closed, binary frame dropped", self.peer)

    async def _relay_loop(self) -> None:
        link = self.pairing.out_dir
        while True:
            try:
                client = await rc.RelayClient.connect(
                    self.cfg.relay_url, self.peer, link, binary=True
                )
            except rc.RelayError as exc:
                log.warning("%s: %s; retrying in %.0f s", self.peer, exc, RECONNECT_S)
                await asyncio.sleep(RECONNECT_S)
                continue
            frames_as = "binary" if client.binary else "JSON"
            log.info("%s: on the relay, link %s, %s frames", self.peer, link, frames_as)
            self._client = client
            self.connected.set()
            try:
                async for msg in client.incoming():
                    try:
                        if isinstance(msg, bytes):
                            await self.on_binary(msg)
                        else:
                            await self.on_relay(msg)
                    except Exception:  # one bad message must not drop the relay session
                        what = "binary frame" if isinstance(msg, bytes) else msg.get("type")
                        log.exception("%s: relay message %s failed", self.peer, what)
            finally:
                self._client = None
                self.connected.clear()
                with contextlib.suppress(Exception):
                    await client.close()
                await self._apply(self.pairing.reset())
                self.sunk.clear()
                self.legs.clear()
            log.warning("%s: relay connection lost; every pair ended", self.peer)
            await asyncio.sleep(RECONNECT_S)

    async def on_relay(self, msg: dict[str, Any]) -> None:
        kind, call_id = msg.get("type"), str(msg.get("call_id", ""))
        if kind == "hangup":
            self._forget_leg(call_id)
        if kind == "call_incoming":
            log.info("%s: incoming %s (tier %s)", self.peer, call_id, msg.get("tier"))
            leg = msg.get("leg")
            if isinstance(leg, int) and not isinstance(leg, bool):
                self.legs[leg] = call_id  # a freed id may come back for a new call
            await self._apply(self.pairing.incoming(msg, self.clock()))
        elif (sender := self.senders.get(call_id)) is not None:
            await sender.handle(msg)
            if sender.done.is_set():
                self.senders.pop(call_id, None)
                log.info("%s: %s %s (%s)", self.peer, call_id, sender.state, sender.reason)
                await self._apply(self.pairing.out_ended(sender.pair, busy=sender.state == "busy"))
        elif (rx := self.inbound.get(call_id)) is not None:
            if kind == "frame":
                rx.tier = int(msg.get("tier", rx.tier))
                await rx.receiver.handle(msg)
            elif kind == "tier_changed":
                rx.tier = int(msg.get("tier", rx.tier))
            elif kind == "hangup":
                await self._apply(self.pairing.in_hangup(call_id))
        elif call_id in self.sunk:
            if kind == "frame":
                self.sunk[call_id] += 1
            elif kind == "hangup":
                self.sunk.pop(call_id, None)
                await self._apply(self.pairing.in_hangup(call_id))
        elif kind == "hangup":  # an inbound leg still waiting for a phone
            await self._apply(self.pairing.in_hangup(call_id))
        # Anything else (frames of a leg with no phone yet, busy notices) is dropped.

    async def on_binary(self, data: bytes) -> None:
        """A binary frame (4.3): to the inbound leg its `leg` byte names, like a JSON `frame`."""
        try:
            frame = binframes.decode(data)
        except ValueError as exc:
            log.debug("%s: bad binary frame: %s", self.peer, exc)
            return
        call_id = self.legs.get(frame.leg, "")
        if (rx := self.inbound.get(call_id)) is not None:
            rx.tier = frame.tier
            await rx.receiver.handle_binary(data)
        elif call_id in self.sunk:
            self.sunk[call_id] += 1
        # A leg with no phone yet, or one already over: dropped, as for JSON frames.

    def _forget_leg(self, call_id: str) -> None:
        for leg, cid in list(self.legs.items()):
            if cid == call_id:
                del self.legs[leg]

    # --- phones --------------------------------------------------------------------------------

    async def handle_phone(self, leg: PhoneLeg) -> None:
        """One phone call from start to hangup; its audio feeds the pair's sender leg."""
        phone_id = leg.leg_id
        phone = Phone(leg)
        self.phones[phone_id] = phone
        log.info("%s: phone %s up", self.peer, _mask(phone_id))
        try:
            # Ringback until the far side plays (`_start_receiver` stops it).
            phone.tone = self._spawn(play_paced(leg, tone(*RINGBACK), loop_forever=True), "ring")
            await self._apply(self.pairing.phone_up(phone_id, self.clock()))
            async for pcm in leg.frames():
                sender = phone.sender
                if sender is not None and not sender.done.is_set():
                    await sender.push(pcm)
        finally:
            self.phones.pop(phone_id, None)
            phone.stop_tone()
            log.info("%s: phone %s down", self.peer, _mask(phone_id))
            await self._apply(self.pairing.phone_down(phone_id))

    # --- actions -------------------------------------------------------------------------------

    async def _apply(self, actions: list[Action]) -> None:
        for action in actions:
            if isinstance(action, Dial):
                if self._client is None:  # no relay: the call would ring forever
                    log.warning("%s: relay down, pair %s is busy", self.peer, action.pair)
                    await self._apply(self.pairing.out_ended(action.pair, busy=True))
                    continue
                await self._start_sender(action, action.dial)
            elif isinstance(action, Answer):
                self._start_receiver(action.pair, action.phone, action.in_call)
                await self._start_sender(action, None)
            elif isinstance(action, Listen):
                self._start_receiver(action.pair, action.phone, action.in_call)
            elif isinstance(action, Reject):
                log.info("%s: rejected %s", self.peer, action.call_id)
                self._forget_leg(action.call_id)
                await self.send(rc.hangup(action.call_id))
            elif isinstance(action, Sink):
                self.sunk.setdefault(action.call_id, 0)
            elif isinstance(action, HangupPhone):
                if (phone := self.phones.get(action.phone)) is not None:
                    phone.stop_tone()
                    await phone.leg.hangup()
            else:
                ending = self._spawn(self._end(action), f"end {action.pair}")
                self._ending.add(ending)
                ending.add_done_callback(self._ending.discard)

    async def _start_sender(self, action: Dial | Answer, dial: str | None) -> None:
        phone = self.phones.get(action.phone)
        if phone is None:
            return
        sender = SenderLeg(
            self.send,
            pair=action.pair,
            direction=self.pairing.out_dir,
            to=self.far_peer,
            caller_id=self.peer,
            label=f"Geçit {self.cfg.name.upper()}",
            kadem=action.kadem,
            live=action.live,
            dial=dial,
            text=self.text,
            mimi=self.mimi,
            gate=phone.gate,
            select=self.select,
            monotonic=self.clock,
            send_bytes=self.send_bytes if self._client and self._client.binary else None,
            seal_key=self.seal_key,
        )
        phone.sender = sender
        self.senders[sender.call_id] = sender
        log.info("%s: dialling %s", self.peer, sender.call_id)
        await sender.start()

    def _start_receiver(self, pair: str, phone_id: str, in_call: str) -> None:
        phone = self.phones.get(phone_id)
        if phone is None:
            return
        phone.stop_tone()
        receiver = Receiver(
            phone.leg,
            call_id=in_call,
            gate=phone.gate,
            speaker=self.speaker,
            mimi=self.mimi,
            clock=self.clock,
            seal_key=self.seal_key,
        )
        if self._announces:
            if self._announcement is not None:  # queued before any far-side audio
                receiver.playout.add(self._announcement, self.clock(), speech=True)
            else:
                self._spawn(self._announce(in_call, receiver), f"announce {in_call}")
        task = self._spawn(receiver.run(), f"play {in_call}")
        self.inbound[in_call] = Inbound(in_call, pair, self.pairing.in_dir, receiver, task)
        log.info("%s: playing %s", self.peer, in_call)

    # --- opening announcement ------------------------------------------------------------------

    @property
    def _announces(self) -> bool:
        return self.seal_key is not None and self.speaker is not None

    async def _render_announcement(self) -> bytes:
        """`ANNOUNCEMENT` as 8 kHz PCM, spoken by Piper the first time only."""
        if self._announcement is None and self.speaker is not None:
            pcm = await asyncio.to_thread(self.speaker.speak, ANNOUNCEMENT)
            audio = resample(to_float(pcm), TTS_SAMPLE_RATE, PHONE_SAMPLE_RATE)
            self._announcement = to_int16(audio).tobytes()
        return self._announcement or b""

    async def _announce(self, in_call: str, receiver: Receiver) -> None:
        """Queue the announcement once it is rendered (models not warmed at start)."""
        pcm = await self._render_announcement()
        rx = self.inbound.get(in_call)
        if pcm and rx is not None and rx.receiver is receiver:  # the pair may be over already
            receiver.playout.add(pcm, self.clock(), speech=True)

    async def _end(self, end: End) -> None:
        """Stop playing, hang up the phone (busy tone first if busy), let the outbound leg send
        what is left, then hang up the inbound leg."""
        log.info("%s: pair %s over%s", self.peer, end.pair, " (busy)" if end.busy else "")
        for call_id, rx in list(self.inbound.items()):
            if rx.pair == end.pair:
                del self.inbound[call_id]
                await rx.receiver.close()
        phone = self.phones.get(end.phone) if end.phone is not None else None
        sender = next((s for s in self.senders.values() if s.pair == end.pair), None)
        if phone is not None:
            phone.stop_tone()
            phone.sender = None
            if end.busy:
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(BUSY_S):
                        await play_paced(phone.leg, tone(*BUSY), loop_forever=True)
            await phone.leg.hangup()
        if sender is not None:
            await sender.close()
            self.senders.pop(sender.call_id, None)
        if end.hangup_in is not None:
            self._forget_leg(end.hangup_in)
            await self.send(rc.hangup(end.hangup_in))

    # --- metrics (contract 4.5) ----------------------------------------------------------------

    def metrics(self) -> dict[str, Any]:
        legs = [s.metrics() for s in self.senders.values()]
        for rx in self.inbound.values():
            r = rx.receiver
            legs.append(
                {
                    "call_id": rx.call_id,
                    "pair": rx.pair,
                    "dir": rx.direction,
                    "role": "rx",
                    "tier": rx.tier,
                    "codec_ready": {"2": self.mimi is not None, "tts": self.speaker is not None},
                    "rx_frames": r.frames_in,
                    "rx_lost": r.reorder.lost,
                    "concealed_ms": round(r.concealed_s * 1000),
                    "playout_ms": round(r.playout.queued_s * 1000),
                }
            )
        return {"type": "metrics", "t_ms": rc.epoch_ms(), "legs": legs}

    async def _tick_loop(self) -> None:
        while True:
            await asyncio.sleep(METRICS_S)
            try:
                await self._apply(self.pairing.tick(self.clock()))
                if self._client is not None:
                    await self.send(self.metrics())
            except Exception:
                log.exception("%s: tick failed", self.peer)


def _warm_mimi(pool: MimiPool) -> None:
    """Load every model of the pool and run one encode and decode on each (blocking)."""
    from kadem.codecs.neural import PAYLOAD_BYTES_PCM, MimiDecoder, MimiEncoder

    models = []
    try:
        while (model := pool.acquire()) is not None:
            models.append(model)
            payloads = MimiEncoder(model=model).encode_frames(bytes(PAYLOAD_BYTES_PCM * 2))
            decoder = MimiDecoder(model=model)
            for payload in payloads:
                decoder.decode_frame(payload)
    finally:
        for model in models:
            pool.release(model)  # the next `acquire` resets its streaming state


def _mask(leg_id: str) -> str:
    """Only the last two characters of a phone leg id go to the logs (contract 8.3)."""
    return f"..{leg_id[-2:]}"
