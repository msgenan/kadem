"""Gateway sender leg: one phone leg's 8 kHz audio toward the far gateway (contract 8.3-8.4).

A sender leg is the outbound relay call of a pair (`call_id` = `<pair>-<dir>`). It does what the
edge does for a browser caller, with the phone leg as the microphone and no push-to-talk:

- **Tier 1 sends all the time, tier 2 only while speaking** (owner decision K3, changed for tier
  1 in #176): every 20 ms phone frame goes through the streaming `Segmenter` (8 kHz) and a
  `StreamResampler` (8 -> 24 kHz). In tier 1 every frame feeds Opus as it comes, like a plain
  call. In tier 2, while the segmenter is inside an utterance, the 24 kHz audio feeds Mimi,
  starting with a short pre-roll so the first syllable is kept; when the utterance ends the last
  partial frame is padded with silence, and in silence nothing is sent. Tier 3 sends no audio.
  The segmenter cuts the text utterances the same way in every tier.
- **Text in every tier** (Kadem on): each utterance the segmenter cuts (at most `MAX_UTTERANCE_S`)
  is transcribed by the shared `TextChannel` (8 kHz) and sent as an `utterance` AnlamPacket with
  prosody and text only: no location, no counts and no intro between two phones. The frame carries
  the tier the utterance's audio went in: the tier of its last audio frame when all of it left as
  audio, else tier 3 (cut in tier 3, or across a step down to it). The far gateway reads only tier-3
  utterances aloud, so speech that was heard is not read again (#145).
- **Echo gate**: while the receiver leg plays the far side into the same phone (`EchoGate`), the
  frames count as silence and go to the encoder as zeros, so the far side is not sent back. While
  the caller is inside an utterance the leg sets `near_speaking`, so the receiver does not start
  the far side's TTS (which would shut the gate) in the middle of the sentence (#201).
- **Tiers**: acks feed a `LinkMeter`, a `TierSelector` steps the call down at once on a bad link
  and back up slowly; a dial that finds the line full asks again one tier lower with the same
  `call_id`. Kadem off stays in tier 1 and a full line ends the leg as `busy`.
- **A tier change cuts the utterance** being spoken (#151, contract 8.4), so no part of it is heard
  twice or lost. Down to tier 3: the part before the change was heard, it is cut after the quietest
  20 ms of the last `DOWN_LOOKBACK_S` (a word gap if there is one) and its text goes in the old
  tier, not read; the rest is read. Up from tier 3: audio waits for the first pause within
  `UP_WAIT_S`, the part before it is read and the rest is heard. A part too short to transcribe
  is not cut off: down, the whole utterance is read; up, audio starts with the next utterance.
- **Tier-1 rate** (contract 8.4, #155, #170): with a wide rate (`opus_wide_bps` above 6000, 16 kbps
  by default) and Kadem on, tier 1 starts at that rate and a mildly bad link first narrows it to
  the 6 kbps floor before tier 2 (a sharp drop skips the floor, `tier_select.sharp`); the selector
  widens it again after its hold. A `TwoRateOpus` keeps both encoders warm on the same audio, so a
  narrowing starts at the next frame, also inside speech, with no seam; a widening waits for the
  next pause between utterances. Back up from tier 2 the call lands on the floor. Kadem off, or
  `opus_wide_bps` 6000, stays at 6 kbps with one encoder.
- **Tier-2 codebooks** (contract 8.4, #174): tier 2 sends 8 Mimi codebooks (the floor admission
  reserves) unless `mimi_wide_k` turns on its wide step (off by default): then, with Kadem on, 16
  while the link carries them and 8 otherwise. It is one Mimi stream that computes 16; only how
  many go in a payload changes, so a narrowing takes effect at the next payload, also inside
  speech, and the far decoder reads the count from the payload's length. A widening waits for a
  pause between utterances. A step down from tier 1 starts at 16 when tier 1's last measurement
  shows the link carrying it, else at 8; a climb from tier 3 starts at 8.
- **Mimi**: the tier-2 encoder takes its own model from the gateway's `MimiPool` and gives it back
  when the leg goes up to tier 1 or ends. Through tier 3 it keeps the model, so a return to tier 2
  goes on with the stream the far decoder is in (the far side resets its decoder only after tier-1
  audio, `receiver`). No free model counts as a refused tier (tier 3 next).
  Mimi encodes in a worker thread (one call at a time, under the audio lock, so frames keep their
  order) so the event loop stays free for the other leg, the relay socket and acks (#118); a
  model is given back only once its thread is done. Opus is fast enough to stay on the loop.

The leg does not own the relay connection: the gateway process reads the relay and hands this
leg the messages with its `call_id` (`handle`); `send` writes one message to the relay. Given
`send_bytes` (the process said `"binary":true` in `hello`) and a `leg` in `call_accepted`, frames
go out through it as binary frames (`gateway.frames`, contract 4.3); otherwise as JSON.

Given `seal_key` (the master key from `KADEM_GATEWAY_KEY`), every frame payload is sealed with
the leg's `LegSeal` (`gateway.seal`, contract 8.4) just before it leaves; the 16-byte tag is part of
the payload in the leg's byte counts and acks (contract 3). Without it frames leave unsealed.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import time
from collections import deque
from collections.abc import AsyncIterable, Awaitable, Callable
from typing import Any, Protocol, cast

import numpy as np

from kadem.codecs import anlam
from kadem.codecs.anlam import Location
from kadem.codecs.audio import SAMPLE_RATE, frame_db, to_int16
from kadem.codecs.bitpack import (
    FRAME_MS,
    FRAMES_PER_PAYLOAD,
    NUM_CODEBOOKS,
    WIDE_CODEBOOKS,
    payload_size,
)
from kadem.codecs.neural import PAYLOAD_BYTES_PCM
from kadem.codecs.opus import (
    BITRATE,
    PACKET_BYTES_PCM,
    PACKETS_PER_FRAME,
    WIDE_BITRATE,
    OpusEncoder,
    TwoRateOpus,
)
from kadem.codecs.telephony import PHONE_FRAME_S, PHONE_SAMPLE_RATE, StreamResampler
from kadem.edge import relay_client as rc
from kadem.edge.meaning import TextChannel
from kadem.edge.measure import LinkMeter
from kadem.edge.tier_select import BOTTOM, SelectConfig, TierSelector, verdict
from kadem.gateway import frames
from kadem.gateway.mimi_pool import MimiPool
from kadem.gateway.seal import TAG_BYTES, LegSeal
from kadem.gateway.segmenter import ONSET_S, EchoGate, Segmenter
from kadem.gateway.segmenter import Utterance as Speech

log = logging.getLogger("kadem.gateway.sender")

TIER_FRAME_PCM = {1: PACKET_BYTES_PCM * PACKETS_PER_FRAME, 2: PAYLOAD_BYTES_PCM}  # 24 kHz bytes
MAX_UTTERANCE_S = 8.0  # one text packet at least this often while someone talks on
DOWN_LOOKBACK_S = 0.2  # down to tier 3 mid-utterance: cut at the quietest frame this far back
UP_WAIT_S = 0.3  # up from tier 3 mid-utterance: start audio at the first pause within this
# Audio before the onset that is sent with a talk spurt. The far side plays the whole spurt this
# much later, so it is kept short (#144); the segmenter's own `PAD_S` (Whisper's cut) is longer.
AUDIO_PAD_S = 0.06
PREROLL_FRAMES = round((AUDIO_PAD_S + ONSET_S) / PHONE_FRAME_S)
STATIONARY_DB = 6.0  # an utterance whose frame levels spread less than this is line noise
TICK_S = 0.25  # measurement and tier decision
SHOW_WINDOW_MS = 2000  # the metrics' rates cover the last 2 s of acks
TEXT_DRAIN_S = 5.0  # on hangup, wait at most this long for utterances still being transcribed
ACK_DRAIN_S = 3.0  # then this long for acks: queue_ms_max (1.5 s) + latency, with margin
NO_PLACE = Location(lat_e5=0, lon_e5=0)  # TextChannel needs one; stripped before sending

SendJson = Callable[[dict[str, Any]], Awaitable[None]]
SendBytes = Callable[[bytes], Awaitable[None]]


class AudioEncoder(Protocol):
    def encode_frames(self, pcm: bytes) -> list[bytes]: ...


class MimiStream(AudioEncoder, Protocol):
    codebooks: int  # codes per Mimi frame in the next payloads


def _mimi_encoder(model: Any) -> MimiStream:
    from kadem.codecs.neural import MimiEncoder

    return MimiEncoder(model=model)


def _release_after(done: asyncio.Future[list[bytes]], pool: MimiPool, model: Any) -> None:
    """Give the model back once the encode thread that used it is over."""
    if not done.cancelled():
        done.exception()  # retrieved: a failed encode after the leg ended is not worth a warning
    pool.release(model)


def phone_packet(payload: bytes) -> bytes:
    """An utterance AnlamPacket between two phones: prosody and text only (contract 8.4)."""
    fields = anlam.decode(payload)
    return anlam.encode(dataclasses.replace(fields, location=None, counts=None))


def is_line_noise(audio: np.ndarray, sample_rate: int) -> bool:
    """True for an utterance that is steady noise, not speech: its 20 ms levels barely move.

    At call start on a noisy line the segmenter's noise floor needs a few seconds to rise to the
    line level and cuts the noise as speech; Whisper would make words up from it.
    """
    db = frame_db(audio, sample_rate)
    if db.size < 2:
        return True
    lo, hi = np.percentile(db, [10, 90])
    return float(hi - lo) < STATIONARY_DB


class SenderLeg:
    """The outbound leg of one pair: phone audio in (`push`), relay messages out (`send`).

    `caller_id` and `label` go to the relay as they are, so they must already be masked
    (contract 8.3: never a phone number).
    """

    def __init__(
        self,
        send: SendJson,
        *,
        pair: str,
        direction: str,
        to: str,
        caller_id: str,
        label: str,
        kadem: bool = True,
        live: bool = True,
        dial: str | None = None,
        text: TextChannel | None = None,
        mimi: MimiPool | None = None,
        mimi_encoder: Callable[[Any], MimiStream] = _mimi_encoder,
        gate: EchoGate | None = None,
        select: SelectConfig | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        send_bytes: SendBytes | None = None,
        seal_key: bytes | None = None,
        opus_wide_bps: int = WIDE_BITRATE,  # BITRATE: no wide step, one encoder
        mimi_wide_k: int = NUM_CODEBOOKS,  # tier 2's wide step; 8 (default) keeps it off (#174)
    ) -> None:
        self._send = send
        self._send_bytes = send_bytes
        self.pair, self.direction, self.to = pair, direction, to
        self.call_id = f"{pair}-{direction}"
        self._seal = LegSeal(seal_key, self.call_id) if seal_key is not None else None
        self.caller_id, self.label = caller_id, label
        self.kadem, self.live, self.dial = kadem, live, dial
        self._text = text if text is not None else TextChannel(sample_rate=PHONE_SAMPLE_RATE)
        if self._text.sample_rate != PHONE_SAMPLE_RATE:
            raise ValueError("the sender's text channel must run at the phone rate (8 kHz)")
        self._mimi = mimi
        self._mimi_encoder = mimi_encoder
        self._gate = gate
        self._select = select
        self._monotonic = monotonic
        # Tier 1's wide rate above the 6 kbps floor (contract 8.4); Kadem off keeps the floor.
        self._wide_bps = opus_wide_bps if kadem and opus_wide_bps > BITRATE else None
        # Tier 2's wide codebook count above the 8 floor; the pool's models compute that many.
        if not NUM_CODEBOOKS <= mimi_wide_k <= WIDE_CODEBOOKS:
            raise ValueError(f"mimi_wide_k must be {NUM_CODEBOOKS}..{WIDE_CODEBOOKS}")
        self._wide_k = mimi_wide_k if kadem and mimi_wide_k > NUM_CODEBOOKS else None

        self.state = "idle"  # idle -> calling -> connected -> ended | busy | error
        self.reason: str | None = None
        self.tier = 1
        self.done = asyncio.Event()  # set when the leg is over, whoever ended it
        self.codec_ready = {"2": mimi is not None}

        self._segmenter = Segmenter(PHONE_SAMPLE_RATE, max_s=MAX_UTTERANCE_S)
        self._resampler = StreamResampler(PHONE_SAMPLE_RATE, SAMPLE_RATE)
        self._preroll: deque[bytes] = deque(maxlen=PREROLL_FRAMES)
        self._encoders: dict[int, AudioEncoder] = {}
        self._models: dict[int, Any] = {}  # tier -> Mimi model taken from the pool
        self._pending_pcm = 0  # 24 kHz bytes fed to the encoder that have not left as a frame
        self._covered = False  # every frame of the current utterance has left as audio so far
        self._audio_tier = 1  # tier of the last audio frame sent
        self._hold_audio = False  # up from tier 3: no audio until a cut or the next utterance
        self._up_wait = 0  # phone frames left to find a pause to cut at after going up
        self._audio_lock = asyncio.Lock()  # encode + send vs. flush + tier switch
        self._inflight: asyncio.Future[list[bytes]] | None = None  # the Mimi encode thread
        self._meter = LinkMeter()
        self._selector = self._new_selector(1, 0)
        self._sample = self._meter.sample(0)
        self._verdict = "unknown"
        self._seq = 0
        self._leg: int | None = None  # binary-frame short id from `call_accepted`
        self._tx_frames = self._tx_bytes = self._payload_last = 0
        self._settled = 0
        self.relay_up = True  # the gateway clears it when the relay is gone: no acks to wait for
        self.utterances = 0
        self._text_tasks: set[asyncio.Task[None]] = set()
        self._ticker: asyncio.Task[None] | None = None

    # --- call setup ------------------------------------------------------------------------

    async def start(self) -> None:
        """Dial the far gateway in tier 1 and start measuring."""
        if self.state != "idle":
            return
        self._selector = self._new_selector(1, rc.epoch_ms())
        await self._ensure_encoder(1)
        self.state, self.tier = "calling", 1
        self._meter = LinkMeter()
        self._ticker = asyncio.create_task(self._tick_loop())
        await self._request(1)

    async def _request(self, tier: int) -> None:
        msg = rc.call_request(
            self.call_id,
            tier,
            self.kadem,
            self.live,
            self.caller_id,
            self.label,
            to=self.to,
            pair=self.pair,
            direction=self.direction,
            dial=self.dial,
        )
        await self._send(msg)

    async def handle(self, msg: dict[str, Any]) -> None:
        """A relay message for this leg's `call_id`."""
        if msg.get("call_id") != self.call_id:
            return
        kind, now = msg.get("type"), rc.epoch_ms()
        if kind == "ack":
            delivered, t_deliver = bool(msg.get("delivered")), int(msg.get("t_deliver_ms", 0))
            self._meter.acked(int(msg.get("seq", -1)), delivered, t_deliver, now, self.tier)
            self._settled += 1
        elif kind == "call_accepted" and self.state == "calling":
            self.state, self.tier = "connected", int(msg.get("tier", self.tier))
            leg = msg.get("leg")
            if self._send_bytes and isinstance(leg, int) and not isinstance(leg, bool):
                self._leg = leg
            self._selector = self._new_selector(self.tier, now)
            self._retune(entering=True)  # a dial redone in tier 2: its floor
        elif kind == "call_busy" and self.state == "calling":
            await self._busy(msg)
        elif kind == "tier_accepted" and self.state == "connected":
            await self._switch(int(msg.get("tier", self.tier)))
        elif kind == "tier_busy" and self.state == "connected":
            tier = int(msg.get("tier", 0))
            if tier != self.tier and not (tier == 2 and self.tier == 3):
                self._drop_encoder(tier)  # e.g. a Mimi model taken for a refused 1 -> 2 step
            if self.kadem:
                await self._ask_tier(self._selector.busy(tier, now))
        elif kind == "hangup":
            await self._end("ended", "far_hangup")

    async def _busy(self, msg: dict[str, Any]) -> None:
        """A full line: Kadem asks again one tier lower; Kadem off (or a hard failure) ends."""
        tier, reason = int(msg.get("tier", self.tier)), msg.get("reason")
        if not (self.kadem and reason == "no_capacity" and tier < BOTTOM):
            await self._end("busy", str(reason))
            return
        lower = tier + 1
        while not await self._ensure_encoder(lower):
            lower += 1  # tier 3 needs no encoder, so this stops there
        self._drop_encoder(tier)
        self.tier = lower
        self._selector = self._new_selector(lower, rc.epoch_ms())
        await self._request(lower)

    # --- tiers -----------------------------------------------------------------------------

    def _new_selector(self, tier: int, now_ms: int) -> TierSelector:
        return TierSelector(
            tier,
            now_ms,
            self._select,
            wide_step=self._wide_bps is not None,
            mimi_wide_kbps=self._wide_k_kbps(),
        )

    def _wide_k_kbps(self) -> float | None:
        """Tier 2's wide step on the wire (payload bytes, the seal's tag included)."""
        if self._wide_k is None:
            return None
        nbytes = payload_size(FRAMES_PER_PAYLOAD, self._wide_k)
        nbytes += TAG_BYTES if self._seal is not None else 0
        return nbytes * 8 / (FRAMES_PER_PAYLOAD * FRAME_MS)

    def _tier2_k(self) -> int:
        """The codebook count the selector wants now: wide while the link is, else the floor."""
        return self._wide_k if self._wide_k and self._selector.wide else NUM_CODEBOOKS

    def _retune(self, *, entering: bool = False) -> None:
        """Apply the selector's tier-1 rate or tier-2 codebooks; call it under the audio lock.

        Both rates' encoders are warm on the same audio (`TwoRateOpus`), so a narrowing starts at
        the next frame, also inside speech: a widening that queues fills the relay fast, and the
        floor stream goes on without a seam (#170). A widening waits for a pause between
        utterances; tier 1 sends all the time (#176), so it does not wait for an empty frame.
        Tier 2 does the same with its codebooks (one Mimi stream computes 16, #174) at a pause
        with nothing pending; a tier just `entering` starts at its step at once.
        """
        if self.tier == 2:
            self._retune_k(entering)
            return
        encoder = self._encoders.get(1)
        if self.tier != 1 or not isinstance(encoder, TwoRateOpus):
            return
        wide = self._selector.wide
        if encoder.wide != wide:
            if wide and self._segmenter.speaking:  # both streams are aligned: no frame to wait for
                return
            encoder.wide = wide
            log.info("%s: tier 1 at %d kbps", self.call_id, encoder.bitrate // 1000)
        self._selector.rate_applied(rc.epoch_ms())

    def _retune_k(self, entering: bool) -> None:
        encoder = self._encoders.get(2)
        if encoder is None or self._wide_k is None:
            return
        stream = cast(MimiStream, encoder)  # tier 2's encoder is always a Mimi stream
        k = self._tier2_k()
        if stream.codebooks != k:
            pause = not self._segmenter.speaking and self._pending_pcm <= 0
            if k > stream.codebooks and not (entering or pause):
                return
            stream.codebooks = k
            log.info("%s: tier 2 at %d codebooks", self.call_id, k)
        self._selector.rate_applied(rc.epoch_ms())

    async def _ensure_encoder(self, tier: int) -> bool:
        """Build the tier's encoder off the event loop; False if it cannot be had right now."""
        if tier == 3 or tier in self._encoders:
            return True
        try:
            if tier == 1:
                if self._wide_bps is None:
                    self._encoders[1] = OpusEncoder(BITRATE)
                    return True
                two = TwoRateOpus(self._wide_bps)
                two.wide = self._selector.wide
                self._encoders[1] = two
                return True
            if self._mimi is None:
                return False
            model = await asyncio.to_thread(self._mimi.acquire)
            if model is None:
                log.info("%s: no free Mimi model, tier 2 skipped", self.call_id)
                self.codec_ready["2"] = False
                return False
            try:
                stream = self._mimi_encoder(model)
                stream.codebooks = NUM_CODEBOOKS  # the selector picks the step once granted
                self._encoders[2] = stream
            except BaseException:
                self._mimi.release(model)
                raise
            self._models[2] = model
            self.codec_ready["2"] = True
            return True
        except Exception as exc:  # missing extras or model files: the call goes on without it
            log.warning("%s: cannot load the tier-%d codec: %s", self.call_id, tier, exc)
            self.codec_ready[str(tier)] = False
            return False

    def _drop_encoder(self, tier: int) -> None:
        """Forget the tier's encoder and give its Mimi model back to the pool."""
        self._encoders.pop(tier, None)
        model = self._models.pop(tier, None)
        if model is None or self._mimi is None:
            return
        pool, busy = self._mimi, self._inflight
        if tier == 2 and busy is not None and not busy.done():
            busy.add_done_callback(lambda f: _release_after(f, pool, model))  # e.g. far hangup
        else:
            pool.release(model)

    async def _change_tier(self, tier: int) -> bool:
        if not await self._ensure_encoder(tier):
            return False
        await self._send(rc.tier_change(self.call_id, tier))
        return True

    async def _ask_tier(self, tier: int | None) -> None:
        """Ask for the selector's tier; a codec that cannot be had counts as refused."""
        while tier is not None and not await self._change_tier(tier):
            tier = self._selector.busy(tier, rc.epoch_ms())

    async def _switch(self, tier: int) -> None:
        """The relay granted `tier`: the old tier's last partial frame leaves on the old tier."""
        async with self._audio_lock:
            await self._flush()
            old, self.tier = self.tier, tier
            self._pending_pcm = 0
            if old != tier and not (old == 2 and tier == 3):
                self._drop_encoder(old)  # tier 3 keeps the Mimi stream for the way back up
            if old == 3 and tier < 3 and self._segmenter.speaking:
                self._hold_audio = True
                self._up_wait = round(UP_WAIT_S / PHONE_FRAME_S)
            elif old < 3 and tier == 3 and self._segmenter.speaking:
                self._hold_audio, self._up_wait = False, 0  # no pending up cut in tier 3
                # Cut only if the part so far was heard; else all of it is read as one.
                heard = self._segmenter.split(DOWN_LOOKBACK_S) if self._covered else None
                if heard is not None:
                    self._transcribe(heard, self._audio_tier)
                self._covered = False  # the rest leaves no audio
            self._selector.accepted(tier, rc.epoch_ms())
            if tier == 2:
                self._retune(entering=True)  # into tier 2 at the step the selector chose

    async def _tick_loop(self) -> None:
        while not self.done.is_set():
            await asyncio.sleep(TICK_S)
            if self.state != "connected":
                continue
            try:
                await self.tick()
            except Exception as exc:  # e.g. the relay closing mid-send: keep measuring
                log.warning("%s: tier tick failed: %s", self.call_id, exc)

    async def tick(self) -> None:
        """Measure, and with Kadem on let the selector move the tier."""
        sel, now = self._selector, rc.epoch_ms()
        self._sample = self._meter.sample(now, window_ms=SHOW_WINDOW_MS)
        sample = self._meter.sample(now, sel.changed_ms, sel.window_ms)
        if self.kadem:
            await self._ask_tier(sel.decide(sample, now))
        stepped = self._wide_bps if self.tier == 1 else self._wide_k if self.tier == 2 else None
        if stepped is not None:
            async with self._audio_lock:
                self._retune()  # a step decided now, or in a pause, starts now
        self._verdict = verdict(sample, sel.cfg)

    # --- audio and text --------------------------------------------------------------------

    async def run(self, frames: AsyncIterable[bytes]) -> None:
        """Feed a phone leg's frames until it ends, then hang this leg up."""
        try:
            async for pcm in frames:
                if self.done.is_set():
                    break
                await self.push(pcm)
        finally:
            await self.close()

    async def push(self, pcm: bytes) -> None:
        """One chunk of 8 kHz s16le phone audio (normally a 20 ms frame)."""
        if self.done.is_set():
            return
        muted = self._gate is not None and not self._gate.is_open(self._monotonic())
        wide = to_int16(self._resampler.process(pcm)).tobytes()
        if muted:
            wide = bytes(len(wide))  # the far side's echo: keep the timing, not the sound
        was = self._segmenter.speaking
        ended = self._segmenter.push(pcm, muted=muted)
        speaking = self._segmenter.speaking
        if self._gate is not None:
            self._gate.near_speaking = speaking  # the far side's TTS waits for this turn (#201)
        self._preroll.append(wide)
        if speaking and not was:  # an utterance starts: audio may start again after tier 3
            self._hold_audio = False
            self._covered = True
        elif self._hold_audio and self._up_wait > 0 and not ended:
            self._up_wait -= 1
            if self._segmenter.pause or self._up_wait == 0:
                read = self._segmenter.split()  # this frame is the last one read
                if read is not None:
                    self._transcribe(read, BOTTOM)
                    self._hold_audio, self._covered = False, True
                    self._preroll.clear()  # audio starts with the next frame
                    return
                self._up_wait = 0  # too short to cut: audio waits for the next utterance
        if self.tier == 1:  # all the time, like a plain call (#176); the VAD only cuts the text
            self._preroll.clear()  # every frame leaves as it comes: no pre-roll, no end padding
            if self._hold_audio and not speaking:  # up from tier 3, nothing half heard: start now
                self._hold_audio, self._up_wait = False, 0
            if self._hold_audio or not await self._encode([wide], end=False):
                self._covered = False
        elif speaking or was:
            chunks = list(self._preroll)  # just started: the pre-roll; else only this chunk
            self._preroll.clear()
            if self._hold_audio or not await self._encode(chunks, end=not speaking):
                self._covered = False
        for speech in ended:
            self._transcribe(speech, self._audio_tier if self._covered else BOTTOM)
            if speaking:  # a long one cut at MAX_UTTERANCE_S: the next one starts here
                self._hold_audio = False
                self._covered = self.tier < BOTTOM

    async def _encode(self, chunks: list[bytes], *, end: bool) -> bool:
        """Encode and send; False when this audio cannot leave as audio (tier 3, not connected)."""
        if self.state != "connected":
            return False
        async with self._audio_lock:
            encoder = self._encoders.get(self.tier) if self.tier < BOTTOM else None
            if encoder is None:
                return False
            for chunk in chunks:
                self._pending_pcm += len(chunk)
                payloads = await self._encode_frames(encoder, chunk)
                if self.state != "connected":
                    return False  # the leg ended while the thread was encoding
                await self._send_audio(payloads)
            if end:
                await self._flush()
                self._retune()
        return True

    async def _send_audio(self, payloads: list[bytes]) -> None:
        for payload in payloads:
            self._pending_pcm -= TIER_FRAME_PCM[self.tier]
            self._audio_tier = self.tier
            await self._send_frame("audio", payload)

    async def _flush(self) -> None:
        """Pad the last partial frame with silence so the end of an utterance is not lost."""
        encoder = self._encoders.get(self.tier)
        if encoder is None or self._pending_pcm <= 0 or self.state != "connected":
            return
        pad = TIER_FRAME_PCM[self.tier] - self._pending_pcm % TIER_FRAME_PCM[self.tier]
        self._pending_pcm += pad
        payloads = await self._encode_frames(encoder, bytes(pad))
        if self.state == "connected":
            await self._send_audio(payloads)

    async def _encode_frames(self, encoder: AudioEncoder, pcm: bytes) -> list[bytes]:
        """Opus on the loop; Mimi in a thread that a cancelled caller leaves running."""
        if self.tier != 2:
            return encoder.encode_frames(pcm)
        if self._inflight is not None and not self._inflight.done():
            # A cancelled caller left its thread on this encoder: never two at once.
            with contextlib.suppress(Exception):
                await asyncio.shield(self._inflight)
        self._inflight = asyncio.ensure_future(asyncio.to_thread(encoder.encode_frames, pcm))
        return await asyncio.shield(self._inflight)

    async def _send_frame(self, kind: str, payload: bytes, tier: int | None = None) -> None:
        """One frame in the call's tier, or in `tier` (an utterance's audio tier)."""
        tier = self.tier if tier is None else tier
        self._seq += 1
        if self._seal is not None:  # the tag counts as payload (contract 3)
            payload = self._seal.seal(self._seq, payload, tier=tier, kind=kind)
        now = rc.epoch_ms()
        self._meter.sent(self._seq, now, len(payload), tier if kind == "audio" else None)
        self._tx_frames += 1
        self._tx_bytes += len(payload)
        self._payload_last = len(payload)
        if self._leg is not None and self._send_bytes is not None:
            await self._send_bytes(frames.encode(self._leg, self._seq, tier, kind, now, payload))
        else:
            await self._send(rc.frame(self.call_id, self._seq, tier, kind, payload, now))

    def _transcribe(self, speech: Speech, tier: int) -> None:
        """Send the text in `tier`: the utterance's audio tier, or 3 if not all of it was sent."""
        if not self.kadem or self.state != "connected":
            return
        if is_line_noise(speech.audio, PHONE_SAMPLE_RATE):
            log.info(
                "%s: %.1f s of steady line noise, not transcribed", self.call_id, speech.voiced_s
            )
            return
        pcm = to_int16(speech.audio).tobytes()
        task = asyncio.create_task(self._send_utterance(pcm, tier))
        self._text_tasks.add(task)
        task.add_done_callback(self._text_tasks.discard)

    async def _send_utterance(self, pcm: bytes, tier: int) -> None:
        utt = await self._text.utterance(pcm, NO_PLACE)
        if utt is None or self.state != "connected":
            return  # no speech, a hallucination, or the call ended while Whisper was busy
        log.info("%s: utterance %.1f s", self.call_id, utt.speech_s)  # no content in logs
        await self._send_frame("utterance", phone_packet(utt.payload), tier)
        self.utterances += 1

    # --- end -------------------------------------------------------------------------------

    async def close(self) -> None:
        """The phone hung up: send what is left, then hang this leg up. Safe to call twice."""
        if self.done.is_set():
            return
        if self._gate is not None:
            self._gate.near_speaking = False  # the far side's TTS must not wait for a gone caller
        if self.state == "connected":
            try:
                last = self._segmenter.flush()
                async with self._audio_lock:
                    await self._flush()
                if last is not None:
                    self._transcribe(last, self._audio_tier if self._covered else BOTTOM)
                await self._drain_text()
                await self._await_acks()
            except Exception as exc:  # e.g. the relay already gone: the leg must still end
                log.warning("%s: could not send the rest at hangup: %s", self.call_id, exc)
        if self.state in ("calling", "connected"):
            with contextlib.suppress(Exception):
                await self._send(rc.hangup(self.call_id))
        await self._end("ended", self.reason)

    async def _drain_text(self) -> None:
        """Let the last utterance packets leave before the call does: returns as soon as the text
        channel is empty, at most `TEXT_DRAIN_S` later. What is still transcribing then is lost."""
        if not self._text_tasks:
            return
        _, pending = await asyncio.wait(set(self._text_tasks), timeout=TEXT_DRAIN_S)
        if pending:  # no content in logs
            log.warning(
                "%s: %d utterance(s) still transcribing after %.1f s, not sent",
                self.call_id,
                len(pending),
                TEXT_DRAIN_S,
            )

    async def _await_acks(self) -> None:
        """The relay ends a call at once on hangup and drops frames still in its queue."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(ACK_DRAIN_S):
                while self._settled < self._seq and self.state == "connected" and self.relay_up:
                    await asyncio.sleep(0.02)

    async def _end(self, state: str, reason: str | None) -> None:
        if self.done.is_set():
            return
        self.state, self.reason = state, reason
        self.done.set()
        for task in list(self._text_tasks):
            task.cancel()
        if self._ticker is not None and self._ticker is not asyncio.current_task():
            self._ticker.cancel()
        for tier in list(self._encoders):
            self._drop_encoder(tier)

    # --- metrics (contract 4.5, role "tx") -------------------------------------------------

    def _opus_kbps(self) -> float | None:
        """Tier 1's current Opus rate in kbps (16 or 6), None outside tier 1."""
        encoder = self._encoders.get(1)
        if self.tier != 1 or not isinstance(encoder, (OpusEncoder, TwoRateOpus)):
            return None
        return encoder.bitrate / 1000

    def _mimi_k(self) -> int | None:
        """Tier 2's current codebook count (16 or 8), None outside tier 2."""
        encoder = self._encoders.get(2)
        if self.tier != 2 or encoder is None:
            return None
        return cast(MimiStream, encoder).codebooks

    def metrics(self) -> dict[str, Any]:
        s = self._sample
        return {
            "call_id": self.call_id,
            "pair": self.pair,
            "dir": self.direction,
            "role": "tx",
            "state": self.state,
            "tier": self.tier,
            "opus_kbps": self._opus_kbps(),
            "mimi_k": self._mimi_k(),
            "auto": self.kadem,
            "kadem": self.kadem,
            "verdict": self._verdict,
            "codec_ready": dict(self.codec_ready),
            "tx_kbps": round(s.goodput_kbps, 2),
            "tx_frames": self._tx_frames,
            "tx_bytes": self._tx_bytes,
            "payload_bytes_last": self._payload_last,
            "delay_ms": None if s.delay_ms is None else round(s.delay_ms, 1),
            "loss_pct": round(s.loss * 100, 1),
            "stt_queue": len(self._text_tasks),
        }
