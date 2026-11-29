# pyright: reportMissingImports=false
"""Tier table (issue #17): bytes per 10 s and word error rate of every tier on Turkish speech.

Each recording is VAD-trimmed and sent through every tier the way the edge sends it:
- kaynak: uncompressed PCM s16le 24 kHz, Whisper on the clean signal (the baseline);
- tier 1: Opus 6 kbps contract frames, decoded, then Whisper;
- tier 2: Mimi 8 codebooks contract frames, decoded, then Whisper;
- tier 2 wide (row key 4): the same with 16 codebooks, the gateway's wide tier-2 step (#174);
- tier 3: one utterance AnlamPacket built from the clean transcript (as the phone does), decoded,
  and its text compared with the reference. The once-per-call intro packet is not counted.

`--telephone` measures what a gateway sees (contract sections 2 and 8): each recording goes down
to 8 kHz and through a G.711 mu-law round trip first. The source row is then G.711 (64 kbps) heard
by Whisper at 8 kHz, tiers 1-2 encode that phone audio upsampled to 24 kHz, and tier 3 is built
from the 8 kHz transcript, as the sending gateway does.

Every tier that crosses the relay also gets its wire bytes: each frame as the `frame` JSON message
the peer sends (base64 payload included; WebSocket, TCP and IP headers not counted). With
`--telephone` the same frames are also counted as the binary frames the gateways send (contract
4.3: 9 bytes of header and the raw payload), in a column next to the JSON one.

Recordings: `recordings/eval/<voice>/<id>.wav` (one folder per speaker), or
`recordings/eval/<id>.wav` for a single speaker; any sample rate, mono or stereo. Without any,
Piper reads the sentences first as placeholders (`recordings/eval/piper-*/`). Writes `out/eval.md`.

Usage: uv run python -m kadem.eval [--synth] [--telephone] [--voices a,b] [--out out/eval.md]
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from kadem.codecs.telephony import PHONE_SAMPLE_RATE, StreamResampler, ulaw_decode, ulaw_encode
from kadem.edge.relay_client import frame
from kadem.eval.metrics import Clip, TierRow, render_markdown, tier_row
from kadem.gateway.frames import HEADER_BYTES

SENTENCES = Path("data/eval/sentences.json")
RECORDINGS = Path("recordings/eval")
# Piper has one Turkish voice; the second placeholder is the same voice read faster, as in a panic.
PIPER_VOICES = {"piper-dfki": 1.0, "piper-dfki-hizli": 0.8}  # folder -> length_scale
SINGLE_VOICE = "kayit"  # name of the speaker whose WAVs sit directly in recordings/eval
TIER_NAMES = {
    0: "Sıkıştırmasız ses (PCM 16 bit)",
    1: "Opus 6 kbps",
    2: "Mimi 8 codebook",
    3: "Anlam paketi (yalnız metin + alanlar)",
    4: "Mimi 16 codebook",
}
PHONE_TIER_NAMES = {
    0: "Telefon sesi (G.711, 8 kHz)",
    1: "Opus 6 kbps (telefon sesinden)",
    2: "Mimi 8 codebook (telefon sesinden)",
    3: "Anlam paketi (telefon sesinden yazılan metin)",
    4: "Mimi 16 codebook (telefon sesinden)",
}
WIDE_TIER, WIDE_CODEBOOKS = 4, 16  # row key of tier 2 at 16 codebooks (#174)
WIRE_CALL_ID = "gw-a-1"  # a typical gateway call id; its length is part of every message
WIRE_T_MS = 1_764_331_200_000  # a 13-digit epoch ms, the width every real t_send_ms has

log = logging.getLogger("kadem.eval")


def load_sentences(path: Path = SENTENCES) -> dict[str, str]:
    return {s["id"]: s["text"] for s in json.loads(path.read_text(encoding="utf-8"))}


def find_recordings(root: Path, sentences: dict[str, str]) -> dict[str, dict[str, Path]]:
    """voice -> sentence id -> WAV; files whose stem is not a sentence id are ignored."""
    voices: dict[str, dict[str, Path]] = {}
    if not root.is_dir():
        return voices
    flat = {p.stem: p for p in root.glob("*.wav") if p.stem in sentences}
    if flat:
        voices[SINGLE_VOICE] = flat
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        clips = {p.stem: p for p in folder.glob("*.wav") if p.stem in sentences}
        if clips:
            voices[folder.name] = clips
    return voices


def synth_placeholders(root: Path, sentences: dict[str, str]) -> None:
    """Piper reads every sentence in each placeholder voice (existing files are kept)."""
    import soundfile as sf

    from kadem.codecs.audio import SAMPLE_RATE, to_int16
    from kadem.codecs.tts import Speaker

    speaker = Speaker()
    for name, length_scale in PIPER_VOICES.items():
        folder = root / name
        folder.mkdir(parents=True, exist_ok=True)
        for sid, text in sentences.items():
            path = folder / f"{sid}.wav"
            if not path.exists():
                audio = to_int16(speaker.synthesize(text, length_scale))
                sf.write(path, audio, SAMPLE_RATE, subtype="PCM_16")
        log.info("placeholders in %s", folder)


def load_speech(path: Path) -> np.ndarray:
    """Float mono 24 kHz, silence trimmed like the phone trims an utterance."""
    import soundfile as sf

    from kadem.codecs.audio import SAMPLE_RATE, resample, trim_silence

    audio, sr = sf.read(path, dtype="float32", always_2d=True)
    return trim_silence(resample(audio.mean(axis=1), int(sr), SAMPLE_RATE), SAMPLE_RATE)


def resample_stream(audio: np.ndarray, sr_from: int, sr_to: int) -> np.ndarray:
    """`StreamResampler` fed 20 ms at a time, as the gateway feeds it (one call on a whole clip
    builds a tap window per output sample and runs out of memory on long recordings)."""
    rs = StreamResampler(sr_from, sr_to)
    step = sr_from // 50
    parts = [rs.process(audio[i : i + step]) for i in range(0, audio.size, step)]
    return np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)


def to_phone(speech: np.ndarray, sr: int) -> tuple[np.ndarray, bytes]:
    """Speech at `sr` as the phone leg carries it: 8 kHz float after a G.711 mu-law round trip,
    and the mu-law bytes themselves (one byte per sample, 64 kbps)."""
    from kadem.codecs.audio import to_int16

    phone = resample_stream(speech, sr, PHONE_SAMPLE_RATE)
    law = ulaw_encode(to_int16(phone))
    return ulaw_decode(law).astype(np.float32) / 32768, law


def from_phone(phone: np.ndarray, sr: int) -> np.ndarray:
    """8 kHz phone audio upsampled for the tier-1/2 encoders, as the gateway does."""
    return resample_stream(phone, PHONE_SAMPLE_RATE, sr)


def wire_bytes(payloads: list[bytes], tier: int, kind: str) -> int:
    """Bytes of the relay `frame` messages that carry these payloads, one per payload."""
    return sum(
        len(json.dumps(frame(WIRE_CALL_ID, seq, tier, kind, p, WIRE_T_MS)).encode())
        for seq, p in enumerate(payloads, 1)
    )


def wire_bin_bytes(payloads: list[bytes]) -> int:
    """Bytes of the binary frames (4.3) that carry these payloads, one per payload."""
    return sum(HEADER_BYTES + len(p) for p in payloads)


class Tiers:
    """Whisper, Opus and Mimi, loaded once for all clips."""

    def __init__(self) -> None:
        from kadem.codecs.neural import load_mimi
        from kadem.codecs.stt import default_backend

        self.whisper = default_backend()
        # The encoder computes 16 codes per frame; a payload keeps the first 8 or all 16 (#174).
        self.mimi_enc = load_mimi(num_codebooks=WIDE_CODEBOOKS)
        self.mimi_dec = load_mimi()

    def hear(self, audio: np.ndarray, sr: int | None = None) -> tuple[str, list[Any]]:
        from kadem.codecs.audio import SAMPLE_RATE, resample
        from kadem.codecs.stt import WHISPER_SR

        return self.whisper.transcribe(resample(audio, sr or SAMPLE_RATE, WHISPER_SR))

    def opus(self, pcm: bytes) -> tuple[bytes, list[bytes]]:
        from kadem.codecs.opus import PACKET_BYTES_PCM, PACKETS_PER_FRAME, OpusDecoder, OpusEncoder

        # One frame of silence pushes the encoder's lookahead out, then pad to whole frames.
        frame_pcm = PACKET_BYTES_PCM * PACKETS_PER_FRAME
        padded = pcm + bytes(frame_pcm + (-len(pcm)) % frame_pcm)
        frames = OpusEncoder().encode_frames(padded)
        dec = OpusDecoder()
        return b"".join(dec.decode_frame(f) for f in frames), frames

    def mimi(self, pcm: bytes, codebooks: int = 8) -> tuple[bytes, list[bytes]]:
        from kadem.codecs.neural import PAYLOAD_BYTES_PCM, MimiDecoder, MimiEncoder

        for model in (self.mimi_enc, self.mimi_dec):
            model.reset_streaming()  # each clip is its own call
        padded = pcm + bytes((-len(pcm)) % PAYLOAD_BYTES_PCM)
        frames = MimiEncoder(model=self.mimi_enc, codebooks=codebooks).encode_frames(padded)
        dec = MimiDecoder(model=self.mimi_dec)
        return b"".join(dec.decode_frame(f) for f in frames), frames


def measure(
    voices: dict[str, dict[str, Path]], sentences: dict[str, str], telephone: bool = False
) -> dict[int, list[Clip]]:
    from kadem.codecs import anlam
    from kadem.codecs.audio import SAMPLE_RATE, to_float, to_int16
    from kadem.codecs.stt import Transcript
    from kadem.edge.meaning import caller_location, utterance_fields

    tiers = Tiers()
    # Table order: source, tier 1, tier 2 at 8 then 16 codebooks, tier 3.
    clips: dict[int, list[Clip]] = {t: [] for t in (0, 1, 2, WIDE_TIER, 3)}
    for voice, files in voices.items():
        for sid, path in sorted(files.items()):
            ref = sentences[sid]
            speech = load_speech(path)
            if speech.size == 0:  # a silent or broken file would count as 100 % error
                log.warning("%s %s: no speech in %s, skipped", voice, sid, path)
                continue
            seconds = speech.size / SAMPLE_RATE
            if telephone:
                source, law = to_phone(speech, SAMPLE_RATE)
                source_sr, source_bytes = PHONE_SAMPLE_RATE, len(law)
                pcm = to_int16(from_phone(source, SAMPLE_RATE)).tobytes()
            else:
                source, source_sr = speech, SAMPLE_RATE
                pcm = to_int16(speech).tobytes()
                source_bytes = len(pcm)

            clean_text, words = tiers.hear(source, source_sr)
            heard = {0: (clean_text, source_bytes, 0, 0)}
            codecs = (
                (1, tiers.opus),
                (2, tiers.mimi),
                (WIDE_TIER, lambda p: tiers.mimi(p, WIDE_CODEBOOKS)),
            )
            for tier, codec in codecs:
                decoded, frames = codec(pcm)
                wire_tier = 2 if tier == WIDE_TIER else tier
                n_bytes = sum(len(f) for f in frames)
                n_wire = wire_bytes(frames, wire_tier, "audio")
                n_bin = wire_bin_bytes(frames) if telephone else 0
                heard[tier] = (tiers.hear(to_float(decoded))[0], n_bytes, n_wire, n_bin)
            transcript = Transcript(text=clean_text, words=tuple(words), audio=source)
            packet = anlam.encode(utterance_fields(transcript, caller_location(), source_sr))
            n_wire = wire_bytes([packet], 3, "utterance")
            n_bin = wire_bin_bytes([packet]) if telephone else 0
            heard[3] = (anlam.decode(packet).text or "", len(packet), n_wire, n_bin)
            for tier, (hyp, n_bytes, n_wire, n_bin) in heard.items():
                clips[tier].append(Clip(voice, sid, ref, hyp, n_bytes, seconds, n_wire, n_bin))
            log.info("%s %s: %s", voice, sid, clean_text)
    return clips


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m kadem.eval", description=__doc__)
    parser.add_argument("--synth", action="store_true", help="make Piper placeholders first")
    parser.add_argument(
        "--telephone", action="store_true", help="measure 8 kHz G.711 phone audio (gateway)"
    )
    parser.add_argument("--voices", help="comma-separated voice folders to measure (default all)")
    parser.add_argument("--out", type=Path, default=Path("out/eval.md"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    sentences = load_sentences()
    voices = find_recordings(RECORDINGS, sentences)
    if args.synth or not voices:
        synth_placeholders(RECORDINGS, sentences)
        voices = find_recordings(RECORDINGS, sentences)
    if args.voices:
        wanted = set(args.voices.split(","))
        voices = {v: f for v, f in voices.items() if v in wanted}
    if not voices:
        raise SystemExit(f"no recordings in {RECORDINGS}")

    clips = measure(voices, sentences, args.telephone)
    if not clips[0]:
        raise SystemExit("no speech in any recording")
    names = PHONE_TIER_NAMES if args.telephone else TIER_NAMES
    rows: list[TierRow] = [tier_row(t, names[t], c) for t, c in clips.items()]
    measured = [c.voice for c in clips[0]]
    counts = ", ".join(f"{v} ({measured.count(v)} cümle)" for v in voices if v in measured)
    placeholder = any(v.startswith("piper-") for v in voices)
    note = (
        f"{date.today().isoformat()} · Sesler: {counts}."
        + (" Piper sesleri yer tutucudur, gerçek kayıt değildir." if placeholder else "")
        + (
            " Telefon kipi: kayıt 8 kHz'e indirildi ve G.711 mu-law'dan geçirildi (geçidin"
            " duyduğu ses); kaynak satırı G.711 64 kbps, kademe 1-2 bu sesi 24 kHz'e çıkarıp"
            " kodlar, kademe 3 8 kHz yazıdan."
            if args.telephone
            else ""
        )
        + " Bayt yalnız yük baytıdır (sözleşme 3); hat üstü bayt röleye giden JSON frame"
        " mesajıdır (base64 dahil, WebSocket/TCP/IP başlıkları hariç)."
        + (
            " Hat üstü ikili: geçitlerin gönderdiği ikili çerçeve (sözleşme 4.3, 9 bayt başlık"
            " + yük)."
            if args.telephone
            else ""
        )
        + " WER Whisper"
        " large-v3-turbo ile, sayılar ve noktalama normalize edilerek."
        " Kademe 3'te ölçülen, paketteki metnin kendisidir."
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    report = render_markdown(rows, clips, note, args.telephone)
    args.out.write_text(report + "\n", encoding="utf-8")
    print(report.split("## Cümle cümle")[0].rstrip())
    print(f"\n-> {args.out}")


if __name__ == "__main__":
    main()
