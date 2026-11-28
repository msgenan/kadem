"""Temporary listener peer: `python -m kadem.edge.listener` (stands in for the center's /live view).

Connects to the relay as peer `112` and, for every incoming call:
- decodes tier-1 (Opus) and tier-2 (Mimi) audio, with silence in place of lost audio frames so
  the rest of the call keeps its timing;
- decodes `intro` / `utterance` AnlamPackets and prints their text, fields and size;
- in tier 3, where no audio arrives, reads each utterance aloud with Piper, paced like the caller
  (`prosody.tts_segments`), plays it and writes it to `recordings/<call_id>-u<n>.wav`;
- writes the whole call (audio and spoken text in arrival order) to `recordings/<call_id>.wav`
  when it hangs up.
"""

from __future__ import annotations

import argparse
import asyncio
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from kadem.codecs import anlam
from kadem.codecs.anlam import UNKNOWN, AnlamFields, Hazard
from kadem.codecs.neural import PAYLOAD_BYTES_PCM
from kadem.codecs.opus import PACKET_BYTES_PCM, PACKETS_PER_FRAME, SAMPLE_RATE, OpusDecoder
from kadem.codecs.prosody import tts_segments
from kadem.edge import relay_client as rc

HAZARD_NAMES = {
    Hazard.FIRE: "yangın",
    Hazard.GAS: "gaz",
    Hazard.WATER: "su",
    Hazard.ELECTRICITY: "elektrik",
    Hazard.COLLAPSE: "göçme sürüyor",
}


AUDIO_FRAME_PCM = {1: PACKET_BYTES_PCM * PACKETS_PER_FRAME, 2: PAYLOAD_BYTES_PCM}  # 60 / 320 ms


def concealment(
    prev: tuple[int, str, int, int] | None, seq: int, tier: int, t_send_ms: int
) -> bytes:
    """Silence for the audio frames lost right before frame `seq` (contract 4.3: frames carry
    `seq` and `t_send_ms`, the relay drops some). `prev` is the last frame received:
    (seq, kind, tier, t_send_ms).

    Only a gap between two audio frames of the same tier is filled; a gap next to a text packet or
    a tier change cannot say what was lost. A `seq` gap may also hide a lost text frame, so the
    count is capped by how many audio frames fit in the send-time gap (audio leaves in real time).
    """
    if prev is None or prev[1] != "audio" or prev[2] != tier or tier not in AUDIO_FRAME_PCM:
        return b""
    frame_ms = AUDIO_FRAME_PCM[tier] * 1000 / 2 / SAMPLE_RATE
    missing = min(seq - prev[0] - 1, round((t_send_ms - prev[3]) / frame_ms) - 1)
    return bytes(AUDIO_FRAME_PCM[tier] * missing) if missing > 0 else b""


def save_wav(path: Path, pcm: bytes) -> float:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, np.frombuffer(pcm, dtype=np.int16), SAMPLE_RATE, subtype="PCM_16")
    return len(pcm) / 2 / SAMPLE_RATE


def _count(value: int | None) -> str:
    return "?" if value is None or value == UNKNOWN else str(value)


def describe(kind: str, tier: int, size: int, fields: AnlamFields) -> str:
    """One readable line per text packet, as the operator would see it."""
    parts = [f"{kind} {size} B (kademe {tier})"]
    if fields.location is not None:
        parts.append(f"konum {fields.location.lat_e5 / 1e5:.5f},{fields.location.lon_e5 / 1e5:.5f}")
    if fields.counts is not None:
        c = fields.counts
        parts.append(
            f"kişi {_count(c.people)} yaralı {_count(c.injured)} mahsur {_count(c.trapped)}"
        )
        hazards = [name for flag, name in HAZARD_NAMES.items() if c.hazards & flag]
        if hazards:
            parts.append("tehlike " + ", ".join(hazards))
    if fields.prosody is not None:
        p = fields.prosody
        stressed = sum(p.emphasis)
        scales = sorted({s for _, s in tts_segments(fields.text or "", p)})
        scale = "/".join(f"{s:.2f}" for s in scales) or "-"
        parts.append(f"hız {p.rate / 10:.1f} hece/sn, vurgu {stressed}, length_scale {scale}")
    line = "  ".join(parts)
    return f'{line}\n    "{fields.text}"' if fields.text else line


def play_wav(path: Path) -> None:
    """Blocking playback with what the OS ships: winsound on Windows, afplay on macOS."""
    if sys.platform == "win32":
        import winsound

        winsound.PlaySound(str(path), winsound.SND_FILENAME)
    elif sys.platform == "darwin":
        subprocess.run(["afplay", str(path)], check=False)


@dataclass
class CallLog:
    opus: OpusDecoder = field(default_factory=OpusDecoder)
    mimi: Any = None
    pcm: bytearray = field(default_factory=bytearray)
    spoken: int = 0
    last: tuple[int, str, int, int] | None = None  # (seq, kind, tier, t_send_ms) of the last frame
    concealed: int = 0  # bytes of silence put in for lost audio


class Listener:
    def __init__(self, out_dir: Path, speak: bool = True, play: bool = True) -> None:
        self.out_dir = out_dir
        self.speak = speak
        self.play = play
        self.calls: dict[str, CallLog] = {}
        self._speaker: Any = None
        self._mimi_model: Any = None
        self._voice = asyncio.Lock()  # one utterance at a time, in arrival order
        self._speaking: set[asyncio.Task[None]] = set()

    def _load_speaker(self) -> Any:
        if self._speaker is None:
            from kadem.codecs.tts import Speaker

            self._speaker = Speaker()
            _ = self._speaker.voice  # load Piper now, not on the first utterance
        return self._speaker

    def _mimi_decoder(self, log: CallLog) -> Any:
        from kadem.codecs.neural import MimiDecoder, load_mimi

        if log.mimi is None:
            if self._mimi_model is None:
                self._mimi_model = load_mimi()
            log.mimi = MimiDecoder(model=self._mimi_model)
        return log.mimi

    def _warm_mimi(self) -> None:
        """Load Mimi and decode one silent payload, so the first tier-2 frame is not late (#63)."""
        from kadem.codecs.bitpack import FRAMES_PER_PAYLOAD, NUM_CODEBOOKS
        from kadem.codecs.neural import MimiDecoder, load_mimi

        if self._mimi_model is None:
            self._mimi_model = load_mimi()
        MimiDecoder(model=self._mimi_model).decode_codes([[0] * NUM_CODEBOOKS] * FRAMES_PER_PAYLOAD)

    async def warm_up(self) -> None:
        try:
            await asyncio.to_thread(self._warm_mimi)
        except Exception as exc:
            print(f"Mimi could not be loaded now, tier 2 will try again: {exc}", flush=True)
        if self.speak:
            try:
                await asyncio.to_thread(self._load_speaker)
            except Exception as exc:
                print(f"Piper could not be loaded, text will not be spoken: {exc}", flush=True)
                self.speak = False

    async def handle(self, msg: dict[str, Any]) -> None:
        kind, call_id = msg.get("type"), str(msg.get("call_id"))
        if kind == "call_incoming":
            self.calls[call_id] = CallLog()
            print(
                f"call {call_id} from {msg.get('caller')} tier={msg.get('tier')} "
                f"kadem={msg.get('kadem')}",
                flush=True,
            )
        elif kind == "tier_changed" and call_id in self.calls:
            print(f"call {call_id} -> kademe {msg.get('tier')}", flush=True)
        elif kind == "frame" and call_id in self.calls:
            await self._frame(call_id, msg)
        elif kind == "hangup" and call_id in self.calls:
            async with self._voice:  # let the last utterance finish speaking first
                log = self.calls.pop(call_id)
            path = self.out_dir / f"{call_id}.wav"
            seconds = save_wav(path, bytes(log.pcm))
            lost = log.concealed / 2 / SAMPLE_RATE
            print(
                f"call {call_id} ended: {seconds:.1f} s ({lost:.1f} s lost) -> {path}", flush=True
            )

    async def _frame(self, call_id: str, msg: dict[str, Any]) -> None:
        log, tier, payload = self.calls[call_id], int(msg.get("tier", 1)), rc.frame_payload(msg)
        kind, seq, t_send = (
            str(msg.get("kind")),
            int(msg.get("seq", 0)),
            int(msg.get("t_send_ms", 0)),
        )
        if kind == "audio":
            gap = concealment(log.last, seq, tier, t_send)
            log.pcm += gap
            log.concealed += len(gap)
        log.last = (seq, kind, tier, t_send)
        try:
            if kind == "audio" and tier == 1:
                log.pcm += log.opus.decode_frame(payload)
            elif kind == "audio" and tier == 2:
                decoder = await asyncio.to_thread(self._mimi_decoder, log)
                log.pcm += await asyncio.to_thread(decoder.decode_frame, payload)
            elif kind in ("intro", "utterance"):
                fields = anlam.decode(payload)
                print(f"[{call_id}] {describe(kind, tier, len(payload), fields)}", flush=True)
                if kind == "utterance" and tier == 3 and fields.text and self.speak:
                    task = asyncio.create_task(self._say(call_id, fields))
                    self._speaking.add(task)
                    task.add_done_callback(self._speaking.discard)
        except Exception as exc:  # one bad frame must not stop the listener
            print(f"[{call_id}] bad {kind} frame (tier {tier}): {exc}", flush=True)

    async def _say(self, call_id: str, fields: AnlamFields) -> None:
        async with self._voice:
            log = self.calls.get(call_id)
            if log is None or not fields.text:
                return
            speaker = await asyncio.to_thread(self._load_speaker)
            pcm: bytes = await asyncio.to_thread(speaker.speak, fields.text, fields.prosody)
            log.pcm += pcm
            log.spoken += 1
            path = self.out_dir / f"{call_id}-u{log.spoken}.wav"
            seconds = save_wav(path, pcm)
            print(f"[{call_id}] spoken {seconds:.1f} s -> {path}", flush=True)
            if self.play:
                await asyncio.to_thread(play_wav, path)


async def listen(url: str, peer: str, link: str, listener: Listener) -> None:
    client = await rc.RelayClient.connect(url, peer, link)
    print(f"listening as {peer!r} on link {link!r} at {rc.peer_endpoint(url)}", flush=True)
    await listener.warm_up()
    async for msg in client.messages():
        await listener.handle(msg)
    print("relay closed", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m kadem.edge.listener", description=__doc__)
    parser.add_argument("--peer", default="112")
    parser.add_argument("--link", default="main")
    parser.add_argument("--out", type=Path, default=Path("recordings"))
    parser.add_argument("--no-speak", action="store_true", help="print text, do not run Piper")
    parser.add_argument("--no-play", action="store_true", help="write WAVs, do not play them")
    args = parser.parse_args()
    listener = Listener(args.out, speak=not args.no_speak, play=not args.no_play)
    asyncio.run(listen(rc.relay_url(), args.peer, args.link, listener))


if __name__ == "__main__":
    main()
