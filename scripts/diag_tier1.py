# pyright: reportMissingImports=false
"""Issue #144 (P0, tour 1): why tier 1 sounds muffled. Every stage of the chain as a WAV, compared.

Input: Turkish sentences said one after another with a pause between them (default: the eval
recordings, `recordings/eval/<voice>/sNN.wav`, the first `--count` of `--voice`), or one `--wav`.
Each stage is written as an 8 kHz WAV into `--out` and measured against the G.711 source:

  0-g711          the input as the phone leg carries it: 8 kHz, G.711 mu-law round trip
  1-resample      8 -> 24 -> 8 kHz through `StreamResampler` only (no codec)
  2-opus<N>       + Opus at N kbps (contract frames), decoded, back to 8 kHz (offline, no VAD)
  3-gateway<N>    the real chain: phone A -> gateway A (VAD, pre-roll, Opus N kbps) -> relay
                  (64 kbps, 20 ms) -> gateway B (reorder, decode, playout, comfort noise) ->
                  phone B; `--kadem` also runs gateway A's Whisper beside the audio (as on stage)

Measures: level per band (0.1-4 kHz, relative to 0.1-3.4 kHz; "muffled" = the upper bands drop),
voiced seconds (frames above -40 dBFS: VAD clipping drops them), the receivers' counters
(underruns, lost and late frames, dropped audio) and, with `--wer` (loads Whisper), the word error
rate of each stage against the sentences' text.

Usage: uv run python scripts/diag_tier1.py --rates 6,12,16
       uv run python scripts/diag_tier1.py --kadem --wer --out recordings/diag-144
       uv run python scripts/diag_tier1.py --wav ../kadem/recordings/ornek.wav
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from pathlib import Path
from typing import Any

import bench_tier1 as bench
import numpy as np

from kadem.codecs import opus
from kadem.codecs.audio import SAMPLE_RATE, to_int16
from kadem.codecs.telephony import PHONE_SAMPLE_RATE
from kadem.eval.__main__ import (
    RECORDINGS,
    find_recordings,
    from_phone,
    load_sentences,
    load_speech,
    resample_stream,
    to_phone,
)
from kadem.gateway.fakephone import write_wav_8k

GAP_S = 1.2  # pause between sentences: longer than the VAD hangover
BANDS = ((100, 500), (500, 1000), (1000, 2000), (2000, 3000), (3000, 3400), (3400, 4000))
VOICED_DB = -40.0


def pcm16(x: np.ndarray) -> bytes:
    return to_int16(x).tobytes()


def source(args: argparse.Namespace) -> tuple[np.ndarray, str]:
    """The 8 kHz G.711 input (sentences with pauses) and its reference text ('' for `--wav`)."""
    gap = np.zeros(int(PHONE_SAMPLE_RATE * GAP_S), dtype=np.float32)
    if args.wav:
        phone, _ = to_phone(load_speech(Path(args.wav)), SAMPLE_RATE)
        return phone, ""
    sentences = load_sentences()
    voices = find_recordings(args.root, sentences)
    if not voices:
        raise SystemExit(f"no recordings in {args.root}: run `python -m kadem.eval --synth`")
    voice = args.voice or sorted(voices)[0]
    ids = sorted(voices[voice])[: args.count]
    parts, text = [], []
    for sid in ids:
        phone, _ = to_phone(load_speech(voices[voice][sid]), SAMPLE_RATE)
        parts += [phone, gap]
        text.append(sentences[sid])
    return np.concatenate(parts), " ".join(text)


def opus_offline(src: np.ndarray, bitrate: int) -> np.ndarray:
    opus.BITRATE = bitrate
    pcm = pcm16(from_phone(src, SAMPLE_RATE))
    step = opus.PACKET_BYTES_PCM * opus.PACKETS_PER_FRAME
    frames = opus.OpusEncoder().encode_frames(pcm + bytes(step + (-len(pcm)) % step))
    dec = opus.OpusDecoder()
    wide = np.frombuffer(b"".join(dec.decode_frame(f) for f in frames), dtype="<i2")
    return resample_stream(wide.astype(np.float32) / 32768, SAMPLE_RATE, PHONE_SAMPLE_RATE)


def gateway(args: argparse.Namespace, src: np.ndarray, bitrate: int) -> tuple[np.ndarray, dict]:
    """The real chain, in process (`bench_tier1.talk`); phone B's audio after the lead silence."""
    args.bitrate = bitrate
    probe = bench.Probe()
    bench.install(args, probe)
    lead = np.zeros(int(PHONE_SAMPLE_RATE * bench.LEAD_S), dtype=np.float32)
    _, phone_b, _ = asyncio.run(
        bench.talk(args, pcm16(np.concatenate([lead, src])), kadem=args.kadem)
    )
    heard = np.frombuffer(bytes(phone_b.played), dtype="<i2").astype(np.float32) / 32768
    counters: dict[str, Any] = {"frames": len(probe.sent), "taken": len(probe.taken)}
    for rx in probe.receivers:
        if rx.call_id.endswith("-a-b"):
            counters |= {
                "underruns": rx.playout.underruns,
                "lost": rx.reorder.lost,
                "late": rx.reorder.late,
                "dropped_s": round(rx.playout.dropped_bytes / 2 / PHONE_SAMPLE_RATE, 2),
                "concealed_s": round(rx.concealed_s, 2),
            }
    start = int(PHONE_SAMPLE_RATE * (bench.LEAD_S - 0.5))  # pairing ends within the lead
    return heard[start:], counters


def bands(x: np.ndarray) -> list[float]:
    """dB per band of the loudest 60 % of 64 ms windows, relative to 0.1-3.4 kHz."""
    n = 512
    f = np.fft.rfftfreq(n, 1 / PHONE_SAMPLE_RATE)
    w = np.lib.stride_tricks.sliding_window_view(x.astype(np.float64), n)[:: n // 2]
    p = np.abs(np.fft.rfft(w * np.hanning(n), axis=1)) ** 2
    energy = p.sum(axis=1)
    p = p[energy > np.percentile(energy, 40)].mean(axis=0)
    total = p[(f >= 100) & (f < 3400)].sum()
    return [float(10 * np.log10(p[(f >= a) & (f < b)].sum() / total)) for a, b in BANDS]


def voiced_s(x: np.ndarray) -> float:
    frames = x[: x.size // 160 * 160].reshape(-1, 160).astype(np.float64)
    db = 10 * np.log10((frames**2).mean(axis=1) + 1e-12)
    return float((db > VOICED_DB).sum() * 0.02)


class Lines(logging.Handler):
    """Keeps the gateway's end-of-call counter lines (sizes and counts only)."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        if "call down" in msg or "played:" in msg:
            self.lines.append(msg)


def chain(args: argparse.Namespace, src: np.ndarray) -> None:
    """One variant of the receiving chain, heard on phone B, with load and the counter lines."""
    lines = Lines()
    for name in ("kadem.gateway.audiosocket", "kadem.gateway.receiver"):
        logging.getLogger(name).addHandler(lines)
        logging.getLogger(name).setLevel(logging.INFO)
    load_before = os.getloadavg()[0]
    heard, counters = gateway(args, src, args.bitrate)
    load_after = os.getloadavg()[0]
    write_wav_8k(args.out / f"{args.chain}.wav", pcm16(heard))
    extra = ", ".join(f"{k} {v}" for k, v in counters.items())
    print(f"{args.chain}: yük {load_before:.1f} -> {load_after:.1f}; sesli {voiced_s(heard):.1f} s")
    print(f"  {extra}")
    for line in lines.lines:
        print(f"  {line}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    bench.knobs(p)
    p.add_argument("--wav", help="one recording instead of the eval sentences")
    p.add_argument("--root", type=Path, default=RECORDINGS, help="eval recordings folder")
    p.add_argument("--voice", help="eval voice folder (default: the first)")
    p.add_argument("--count", type=int, default=8, help="eval sentences in a row")
    p.add_argument("--rates", default="6", help="Opus kbps, comma separated")
    p.add_argument("--kadem", action="store_true", help="Whisper runs on gateway A, as on stage")
    p.add_argument("--wer", action="store_true", help="word error rate per stage (loads Whisper)")
    p.add_argument("--out", type=Path, default=Path("recordings/diag-144"))
    p.add_argument("--chain", help="one gateway run with the knobs given: write only <CHAIN>.wav")
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    src, text = source(args)
    if args.chain:
        chain(args, src)
        return
    rates = [int(r) * 1000 for r in args.rates.split(",")]
    stages: dict[str, np.ndarray] = {
        "0-g711": src,
        "1-resample": resample_stream(
            resample_stream(src, PHONE_SAMPLE_RATE, SAMPLE_RATE), SAMPLE_RATE, PHONE_SAMPLE_RATE
        ),
    }
    for r in rates:
        stages[f"2-opus{r // 1000}"] = opus_offline(src, r)
    counters: dict[str, dict] = {}
    for r in rates:
        name = f"3-gateway{r // 1000}"
        stages[name], counters[name] = gateway(args, src, r)
    for name, x in stages.items():
        write_wav_8k(args.out / f"{name}.wav", pcm16(x))

    wer: dict[str, str] = {}
    if args.wer:
        from kadem.codecs.audio import resample
        from kadem.codecs.stt import WHISPER_SR, default_backend
        from kadem.eval.metrics import corpus_wer

        whisper = default_backend()

        def transcribe(x: np.ndarray) -> str:
            return whisper.transcribe(resample(x, PHONE_SAMPLE_RATE, WHISPER_SR))[0]

        ref = text or transcribe(src)  # one recording: against the source's own transcript
        for name, x in stages.items():
            wer[name] = f"{corpus_wer([(ref, transcribe(x))]) * 100:.1f} %"

    head = "".join(f" {a / 1000:g}-{b / 1000:g}k |" for a, b in BANDS)
    print(f"| aşama |{head} sesli s | WER | sayaçlar |")
    print("|---|" + "---|" * (len(BANDS) + 3))
    for name, x in stages.items():
        cells = "".join(f" {v:.1f} |" for v in bands(x))
        extra = ", ".join(f"{k} {v}" for k, v in counters.get(name, {}).items()) or "-"
        print(f"| {name} |{cells} {voiced_s(x):.1f} | {wer.get(name, '-')} | {extra} |")
    print(f"\nWAV: {args.out.resolve()}")


if __name__ == "__main__":
    main()
