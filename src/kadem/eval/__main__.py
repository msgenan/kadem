# pyright: reportMissingImports=false
"""Tier table (issue #17): bytes per 10 s and word error rate of every tier on Turkish speech.

Each recording is VAD-trimmed and sent through every tier the way the edge sends it:
- kaynak: uncompressed PCM s16le 24 kHz, Whisper on the clean signal (the baseline);
- tier 1: Opus 6 kbps contract frames, decoded, then Whisper;
- tier 2: Mimi 8 codebooks contract frames, decoded, then Whisper;
- tier 3: one utterance AnlamPacket built from the clean transcript (as the phone does), decoded,
  and its text compared with the reference. The once-per-call intro packet is not counted.

Recordings: `recordings/eval/<voice>/<id>.wav` (one folder per speaker), or
`recordings/eval/<id>.wav` for a single speaker; any sample rate, mono or stereo. Without any,
Piper reads the sentences first as placeholders (`recordings/eval/piper-*/`). Writes `out/eval.md`.

Usage: uv run python -m kadem.eval [--synth] [--voices a,b] [--out out/eval.md]
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from kadem.eval.metrics import Clip, TierRow, render_markdown, tier_row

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
}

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


class Tiers:
    """Whisper, Opus and Mimi, loaded once for all clips."""

    def __init__(self) -> None:
        from kadem.codecs.neural import load_mimi
        from kadem.codecs.stt import default_backend

        self.whisper = default_backend()
        self.mimi_enc = load_mimi()
        self.mimi_dec = load_mimi()

    def hear(self, audio: np.ndarray) -> tuple[str, list[Any]]:
        from kadem.codecs.audio import SAMPLE_RATE, resample
        from kadem.codecs.stt import WHISPER_SR

        return self.whisper.transcribe(resample(audio, SAMPLE_RATE, WHISPER_SR))

    def opus(self, pcm: bytes) -> tuple[bytes, int]:
        from kadem.codecs.opus import PACKET_BYTES_PCM, PACKETS_PER_FRAME, OpusDecoder, OpusEncoder

        # One frame of silence pushes the encoder's lookahead out, then pad to whole frames.
        frame_pcm = PACKET_BYTES_PCM * PACKETS_PER_FRAME
        padded = pcm + bytes(frame_pcm + (-len(pcm)) % frame_pcm)
        frames = OpusEncoder().encode_frames(padded)
        dec = OpusDecoder()
        return b"".join(dec.decode_frame(f) for f in frames), sum(len(f) for f in frames)

    def mimi(self, pcm: bytes) -> tuple[bytes, int]:
        from kadem.codecs.neural import PAYLOAD_BYTES_PCM, MimiDecoder, MimiEncoder

        for model in (self.mimi_enc, self.mimi_dec):
            model.reset_streaming()  # each clip is its own call
        padded = pcm + bytes((-len(pcm)) % PAYLOAD_BYTES_PCM)
        frames = MimiEncoder(model=self.mimi_enc).encode_frames(padded)
        dec = MimiDecoder(model=self.mimi_dec)
        return b"".join(dec.decode_frame(f) for f in frames), sum(len(f) for f in frames)


def measure(voices: dict[str, dict[str, Path]], sentences: dict[str, str]) -> dict[int, list[Clip]]:
    from kadem.codecs import anlam
    from kadem.codecs.audio import SAMPLE_RATE, to_float, to_int16
    from kadem.codecs.stt import Transcript
    from kadem.edge.meaning import caller_location, utterance_fields

    tiers = Tiers()
    clips: dict[int, list[Clip]] = {t: [] for t in TIER_NAMES}
    for voice, files in voices.items():
        for sid, path in sorted(files.items()):
            ref = sentences[sid]
            speech = load_speech(path)
            if speech.size == 0:  # a silent or broken file would count as 100 % error
                log.warning("%s %s: no speech in %s, skipped", voice, sid, path)
                continue
            pcm = to_int16(speech).tobytes()
            seconds = speech.size / SAMPLE_RATE

            clean_text, words = tiers.hear(speech)
            heard = {0: (clean_text, len(pcm))}
            for tier, codec in ((1, tiers.opus), (2, tiers.mimi)):
                decoded, n_bytes = codec(pcm)
                heard[tier] = (tiers.hear(to_float(decoded))[0], n_bytes)
            transcript = Transcript(text=clean_text, words=tuple(words), audio=speech)
            packet = anlam.encode(utterance_fields(transcript, caller_location()))
            heard[3] = (anlam.decode(packet).text or "", len(packet))
            for tier, (hyp, n_bytes) in heard.items():
                clips[tier].append(Clip(voice, sid, ref, hyp, n_bytes, seconds))
            log.info("%s %s: %s", voice, sid, clean_text)
    return clips


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m kadem.eval", description=__doc__)
    parser.add_argument("--synth", action="store_true", help="make Piper placeholders first")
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

    clips = measure(voices, sentences)
    if not clips[0]:
        raise SystemExit("no speech in any recording")
    rows: list[TierRow] = [tier_row(t, TIER_NAMES[t], c) for t, c in clips.items()]
    measured = [c.voice for c in clips[0]]
    counts = ", ".join(f"{v} ({measured.count(v)} cümle)" for v in voices if v in measured)
    placeholder = any(v.startswith("piper-") for v in voices)
    note = (
        f"{date.today().isoformat()} · Sesler: {counts}."
        + (" Piper sesleri yer tutucudur, gerçek kayıt değildir." if placeholder else "")
        + " Bayt yalnız yük baytıdır (sözleşme 3); WER Whisper large-v3-turbo ile, sayılar ve"
        " noktalama normalize edilerek. Kademe 3'te ölçülen, paketteki metnin kendisidir."
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    report = render_markdown(rows, clips, note)
    args.out.write_text(report + "\n", encoding="utf-8")
    print(report.split("## Cümle cümle")[0].rstrip())
    print(f"\n-> {args.out}")


if __name__ == "__main__":
    main()
