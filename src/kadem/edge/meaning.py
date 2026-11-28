"""Text side channel of a Kadem call (contract sections 3 and 5): intro and utterance packets.

With Kadem on, the caller's phone transcribes its own clean microphone signal in every tier:
the intro packet (location + counts, no text) goes out the moment the call is accepted, and one
utterance packet per push-to-talk utterance carries location, counts, prosody and text.
Whisper (via `codecs.stt`) only sees VAD-trimmed speech; the packet builders are pure. Audio is
24 kHz from the browser or 8 kHz from a gateway's phone leg (contract section 2), see `sample_rate`.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass

import numpy as np

from kadem.codecs import anlam
from kadem.codecs.anlam import AnlamFields, Counts, Location
from kadem.codecs.audio import SAMPLE_RATE
from kadem.codecs.fields import extract_counts
from kadem.codecs.prosody import analyze
from kadem.codecs.stt import Transcriber, Transcript

log = logging.getLogger("kadem.edge.meaning")

# The stage caller's position. A laptop's browser location is Wi-Fi based (the venue, or denied),
# so the edge takes a fixed point: Avcılar, a few hundred metres from every scenario incident,
# so the live call shows up as its own report on the map.
DEFAULT_LAT, DEFAULT_LON = 40.98100, 28.72150


def caller_location() -> Location:
    """`KADEM_CALLER_LAT` / `KADEM_CALLER_LON` in degrees, else the default point."""
    lat = float(os.environ.get("KADEM_CALLER_LAT", DEFAULT_LAT))
    lon = float(os.environ.get("KADEM_CALLER_LON", DEFAULT_LON))
    return Location(lat_e5=round(lat * 100_000), lon_e5=round(lon * 100_000))


def intro_packet(location: Location) -> bytes:
    """Sent on `call_accepted`: location and counts only, nothing said yet (all unknown)."""
    return anlam.encode(AnlamFields(location=location, counts=Counts()))


def utterance_fields(
    transcript: Transcript, location: Location, sample_rate: int = SAMPLE_RATE
) -> AnlamFields:
    """All sections of one utterance: key fields from the text, prosody from the trimmed audio."""
    audio = transcript.audio if transcript.audio is not None else np.zeros(0, dtype=np.float32)
    return AnlamFields(
        location=location,
        counts=extract_counts(transcript.text),
        prosody=analyze(audio, sample_rate, transcript.text, transcript.words),
        text=transcript.text,
    )


@dataclass(frozen=True)
class Utterance:
    text: str
    payload: bytes  # encoded AnlamPacket
    speech_s: float  # trimmed speech duration


class TextChannel:
    """Transcribes utterances one at a time off the event loop; Whisper loads on first use."""

    def __init__(
        self, transcriber: Transcriber | None = None, sample_rate: int = SAMPLE_RATE
    ) -> None:
        if transcriber is not None and transcriber.sample_rate != sample_rate:
            raise ValueError("the transcriber and the text channel must use the same sample rate")
        self._transcriber = transcriber
        self.sample_rate = sample_rate
        self._lock = asyncio.Lock()  # FIFO: utterances leave in the order they were spoken

    @property
    def transcriber(self) -> Transcriber:
        if self._transcriber is None:
            self._transcriber = Transcriber(sample_rate=self.sample_rate)
        return self._transcriber

    def _build(self, pcm: bytes, location: Location) -> Utterance | None:
        transcript = self.transcriber.transcribe(pcm)
        if transcript is None:
            return None
        payload = anlam.encode(utterance_fields(transcript, location, self.sample_rate))
        audio = transcript.audio
        speech_s = 0.0 if audio is None else audio.size / self.sample_rate
        return Utterance(transcript.text, payload, speech_s)

    async def utterance(self, pcm: bytes, location: Location) -> Utterance | None:
        """None if there was no speech, Whisper only hallucinated, or the model failed."""
        async with self._lock:
            try:
                return await asyncio.to_thread(self._build, pcm, location)
            except Exception:  # a model failure must not take the call down; audio still flows
                log.exception("transcription failed")
                return None

    async def warm_up(self) -> None:
        """Load Whisper in the background so the first utterance is not delayed by it."""
        async with self._lock:
            try:
                backend = self.transcriber.backend
                await asyncio.to_thread(backend.transcribe, np.zeros(16_000, dtype=np.float32))
            except Exception:
                log.exception("Whisper warm-up failed; utterance packets will not be sent")
