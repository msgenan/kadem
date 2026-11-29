"""Receiving gateway leg (contract 8.4): one inbound relay leg played into a phone leg.

Frames from the relay go through `Reorder` (seq order) to one decode worker, which keeps the
decoders' state in call order:
- tier 1 audio -> Opus, tier 2 audio -> Mimi (a model of its own from the `MimiPool`), both at
  24 kHz, with silence for lost audio frames (`edge.listener.concealment`), then one stream
  resampler to 8 kHz;
- tier 3 utterances -> Piper, paced by the packet's prosody, resampled to 8 kHz as TTS speech.
  Tier 1/2 utterances are not spoken (the audio carries them) unless this leg has no Mimi model,
  in which case tier 2 is spoken like tier 3;
- at a tier change the new decoder's first `FADE_S` fade in, so the switch does not click; tier-2
  audio after tier-1 audio starts from a reset Mimi state, as the sender's encoder does (it takes a
  fresh model when it leaves tier 1 and keeps its stream through tier 3, #145);
- the decoded PCM goes into a `Playout`, and `run` writes one 20 ms frame to the phone leg every
  20 ms, comfort noise when there is nothing to play.

Frames come as JSON `frame` messages (`handle`) or as binary frames (`handle_binary`, contract
4.3) once the gateway process has routed them here by their `leg`; both end up the same.
Given `seal_key` (the master key from `KADEM_GATEWAY_KEY`), each payload is opened with the leg's
`LegSeal` (contract 8.4) as it arrives; a frame that does not open is counted and dropped, so it
plays like a lost one.

While TTS speech is written to the leg, the echo gate (shared with the sending leg of the same
phone) is told, so the far side's words are not cut and sent back. TTS does not start while the
sending leg says its caller is speaking (`EchoGate.near_speaking`, #201): the gate would mute the
rest of that sentence. Logs carry sizes, never text.

With `KADEM_TIER_CUE=1` (`gateway.cue`, off by default) a change of the inbound tier plays a short
tone into the phone (`Playout.cue`); only the tier 3 cue, played with TTS, is counted by the echo
gate, so a tier 1/2 cue does not mute the caller's next words.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any, Protocol

import numpy as np

from kadem.codecs import anlam
from kadem.codecs.anlam import Prosody
from kadem.codecs.audio import SAMPLE_RATE, resample, to_float, to_int16
from kadem.codecs.opus import OpusDecoder
from kadem.codecs.telephony import StreamResampler
from kadem.edge import relay_client as rc
from kadem.edge.listener import concealment
from kadem.gateway import cue as tiercue
from kadem.gateway import frames as binframes
from kadem.gateway.leg import SAMPLE_RATE as PHONE_RATE
from kadem.gateway.leg import PhoneLeg
from kadem.gateway.mimi_pool import MimiPool
from kadem.gateway.pacing import now, sleep_until
from kadem.gateway.playout import FRAME_S, Frame, Playout, Reorder, comfort_db_from_env
from kadem.gateway.seal import LegSeal, SealError
from kadem.gateway.segmenter import EchoGate

log = logging.getLogger(__name__)

FADE_S = 0.02  # fade-in of the first audio after a tier change
LEAD_FRAMES = 2  # written ahead at start, so a leg with its own 20 ms clock never runs dry
UNOPENED_LOG_EVERY = 100  # after the first, one warning per this many frames that did not open


class Voice(Protocol):
    def speak(self, text: str, prosody: Prosody | None = None) -> bytes:
        """PCM s16le mono 24 kHz (`codecs.tts.Speaker`)."""
        ...


class Receiver:
    """Decodes one inbound leg and plays it into `leg` at a steady 20 ms pace."""

    def __init__(
        self,
        leg: PhoneLeg,
        *,
        call_id: str = "",
        gate: EchoGate | None = None,
        speaker: Voice | None = None,
        mimi: MimiPool | None = None,
        playout: Playout | None = None,
        reorder: Reorder | None = None,
        clock: Callable[[], float] = time.monotonic,
        seal_key: bytes | None = None,
        tier_cue: bool | None = None,
    ) -> None:
        self.leg = leg
        self.call_id = call_id or leg.leg_id
        self._seal = LegSeal(seal_key, self.call_id) if seal_key is not None else None
        self.gate = gate
        self.speaker = speaker
        self.mimi = mimi
        self.playout = playout if playout is not None else Playout(comfort_db=comfort_db_from_env())
        self.reorder = reorder if reorder is not None else Reorder()
        self.clock = clock
        on = tiercue.enabled() if tier_cue is None else tier_cue  # None: from KADEM_TIER_CUE
        self._cue = tiercue.TierCue() if on else None
        self.cues = 0  # tier cues queued
        self._opus = OpusDecoder()
        self._down = StreamResampler(SAMPLE_RATE, PHONE_RATE)
        self._prev_audio: tuple[int, str, int, int] | None = None
        self._mimi_model: Any = None
        self._mimi_decoder: Any = None
        self._mimi_failed = False
        self._queue: asyncio.Queue[Frame] = asyncio.Queue()
        self._worker: asyncio.Task[None] | None = None
        self._inflight: asyncio.Future[Any] | None = None  # model call running in a thread
        self._closed = False
        self.frames_in = 0
        self._seq_top: int | None = None  # highest full seq of a binary frame, to restore u16
        self.concealed_s = 0.0
        self.spoken = 0
        self.unopened = 0  # sealed frames that did not open: wrong key, moved or tampered

    async def handle(self, msg: dict[str, Any]) -> None:
        """Take one relay message for this leg; only `frame` messages matter here."""
        if msg.get("type") != "frame" or self._closed:
            return
        try:
            frame = Frame(
                seq=int(msg.get("seq", 0)),
                kind=str(msg.get("kind")),
                tier=int(msg.get("tier", 1)),
                t_send_ms=int(msg.get("t_send_ms", 0)),
                payload=rc.frame_payload(msg),
            )
        except (TypeError, ValueError) as exc:
            log.warning("[%s] bad frame message: %s", self.call_id, exc)
            return
        if (opened := self._open(frame)) is not None:
            self._take(opened)

    async def handle_binary(self, data: bytes) -> None:
        """Take one binary frame of this leg; `seq` and `t_send_ms` are restored to full values."""
        if self._closed:
            return
        try:
            bin_frame = binframes.decode(data)
        except ValueError as exc:
            log.warning("[%s] bad binary frame: %s", self.call_id, exc)
            return
        seq = binframes.restore_seq(self._seq_top, bin_frame.seq)
        t_send = binframes.nearest(rc.epoch_ms(), bin_frame.t_send_ms, binframes.TIME_BITS)
        frame = Frame(seq, bin_frame.kind, bin_frame.tier, t_send, bin_frame.payload)
        if (opened := self._open(frame)) is not None:
            self._take(opened)

    def _open(self, frame: Frame) -> Frame | None:
        """The frame with its payload opened, or None (counted, logged without content)."""
        if self._seal is None:
            return frame
        try:
            payload = self._seal.open(frame.seq, frame.payload, tier=frame.tier, kind=frame.kind)
        except SealError:
            self.unopened += 1
            if self.unopened == 1 or self.unopened % UNOPENED_LOG_EVERY == 0:
                log.warning(
                    "[%s] %d sealed frames did not open (last: seq %d, tier %d, %s, %d B); "
                    "is KADEM_GATEWAY_KEY the same on both gateways?",
                    self.call_id,
                    self.unopened,
                    frame.seq,
                    frame.tier,
                    frame.kind,
                    len(frame.payload),
                )
            return None
        return replace(frame, payload=payload)

    def _take(self, frame: Frame) -> None:
        top = self._seq_top  # JSON and binary frames may mix (4.3)
        self._seq_top = frame.seq if top is None else max(top, frame.seq)
        self.frames_in += 1
        self._submit(self.reorder.push(frame, self.clock()))

    async def tick(self, now: float) -> None:
        """One 20 ms step: release frames that waited long enough, write one frame to the leg."""
        self._submit(self.reorder.pop(now))
        hold = self.gate is not None and self.gate.near_speaking  # turn-taking (#201)
        pcm, speech = self.playout.pull(now, hold_speech=hold)
        if speech and self.gate is not None:
            self.gate.played(now, FRAME_S)
        await self.leg.play(pcm)

    async def run(self) -> None:
        """Play into the leg every 20 ms until `close`."""
        for _ in range(LEAD_FRAMES):
            await self.tick(self.clock())
        due = now()
        while not self._closed:
            await self.tick(self.clock())
            due += FRAME_S
            if due < now() - 10 * FRAME_S:  # stalled (laptop asleep): restart, no burst
                due = now()
            await sleep_until(due)

    async def drain(self) -> None:
        """Wait until every released frame is decoded (tests, and before a clean close)."""
        await self._queue.join()

    async def close(self) -> None:
        """Stop playing and decoding; give the Mimi model back. Does not hang up the leg."""
        if self._closed:
            return
        self._closed = True
        log.info(  # sizes and counts only (#144: dropped audio was invisible on the tour)
            "[%s] played: %d frames in, %d lost, %d late, %d underruns, %.2f s audio dropped, "
            "%.2f s concealed",
            self.call_id,
            self.frames_in,
            self.reorder.lost,
            self.reorder.late,
            self.playout.underruns,
            self.playout.dropped_bytes / 2 / PHONE_RATE,
            self.concealed_s,
        )
        if self._worker is not None:
            self._worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker
        if self._inflight is not None:  # a thread may still hold the model: let it finish first
            with contextlib.suppress(Exception):
                await self._inflight
        self.playout.clear()
        if self._mimi_model is not None and self.mimi is not None:
            self.mimi.release(self._mimi_model)
            self._mimi_model = self._mimi_decoder = None

    def _submit(self, frames: list[Frame]) -> None:
        if not frames or self._closed:
            return
        if self._worker is None:
            self._worker = asyncio.create_task(self._work())
        for frame in frames:
            self._queue.put_nowait(frame)

    async def _work(self) -> None:
        while True:
            frame = await self._queue.get()
            try:
                await self._decode(frame)
            except Exception as exc:  # one bad frame must not stop the leg
                log.warning(
                    "[%s] bad %s frame (tier %d, %d B): %s",
                    self.call_id,
                    frame.kind,
                    frame.tier,
                    len(frame.payload),
                    exc,
                )
            finally:
                self._queue.task_done()

    async def _decode(self, frame: Frame) -> None:
        if self._cue is not None and (way := self._cue.frame(frame.kind, frame.tier, self.clock())):
            self.playout.cue(tiercue.tone(way), echo=frame.tier == 3)  # with TTS only
            self.cues += 1
            log.info("[%s] tier cue %s (tier %d)", self.call_id, way, frame.tier)
        if frame.kind == "audio":
            await self._audio(frame)
        elif frame.kind == "utterance":
            fields = anlam.decode(frame.payload)
            spoken = frame.tier == 3 or (frame.tier == 2 and await self._decoder() is None)
            log.info(
                "[%s] utterance %d B (tier %d)%s",
                self.call_id,
                len(frame.payload),
                frame.tier,
                ", spoken" if spoken else "",
            )
            if spoken and fields.text:
                await self._speak(fields.text, fields.prosody)

    async def _audio(self, frame: Frame) -> None:
        prev = self._prev_audio
        gap = concealment(prev, frame.seq, frame.tier, frame.t_send_ms)
        self._prev_audio = (frame.seq, "audio", frame.tier, frame.t_send_ms)
        switched = prev is not None and prev[2] != frame.tier
        if frame.tier == 1:
            pcm = self._opus.decode_frame(frame.payload)
        elif frame.tier == 2:
            reset = switched and self._mimi_decoder is not None  # a new decoder starts reset
            decoder = await self._decoder()
            if decoder is None:
                return
            if reset and self._mimi_model is not None:
                await self._in_thread(self._mimi_model.reset_streaming)
            pcm = await self._in_thread(decoder.decode_frame, frame.payload)
        else:
            return
        if switched:
            pcm = fade_in(pcm, round(FADE_S * SAMPLE_RATE))
        self.concealed_s += len(gap) / 2 / SAMPLE_RATE
        out = to_int16(self._down.process(gap + pcm)).tobytes()
        self.playout.add(out, self.clock(), steady=frame.tier == 1)

    async def _decoder(self) -> Any:
        """This leg's Mimi decoder, made on first need; None when no model can be had."""
        if self._mimi_decoder is None and not self._mimi_failed:
            if self.mimi is None:
                self._mimi_failed = True
            else:
                try:
                    await self._in_thread(self._acquire, self.mimi)
                    if self._mimi_model is None:
                        raise RuntimeError("every Mimi model is in use")
                    self._mimi_decoder = await self._in_thread(_mimi_decoder, self._mimi_model)
                except Exception as exc:
                    log.warning("[%s] no Mimi, tier 2 is spoken from text: %s", self.call_id, exc)
                    if self._mimi_model is not None:
                        self.mimi.release(self._mimi_model)
                        self._mimi_model = None
                    self._mimi_failed = True
        return self._mimi_decoder

    def _acquire(self, pool: MimiPool) -> None:
        # Stored in the thread itself, so a close during a slow load still gives the model back.
        self._mimi_model = pool.acquire()

    async def _in_thread(self, fn: Callable[..., Any], *args: Any) -> Any:
        """`fn` in a thread; a cancelled caller leaves it running and `close` waits for it."""
        self._inflight = asyncio.ensure_future(asyncio.to_thread(fn, *args))
        return await asyncio.shield(self._inflight)

    async def _speak(self, text: str, prosody: Prosody | None) -> None:
        if self.speaker is None:
            return
        pcm = await asyncio.to_thread(self.speaker.speak, text, prosody)
        audio = resample(to_float(pcm), SAMPLE_RATE, PHONE_RATE)
        self.playout.add(to_int16(audio).tobytes(), self.clock(), speech=True)
        self.spoken += 1


def fade_in(pcm: bytes, samples: int) -> bytes:
    """s16le PCM with its first `samples` ramped up from silence."""
    audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    n = min(samples, audio.size)
    audio[:n] *= np.linspace(0.0, 1.0, n, endpoint=False, dtype=np.float32)
    return audio.astype("<i2").tobytes()


def _mimi_decoder(model: Any) -> Any:
    from kadem.codecs.neural import MimiDecoder

    return MimiDecoder(model=model)
