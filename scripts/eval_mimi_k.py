# pyright: reportMissingImports=false
"""Tier 2 quality vs. Mimi codebooks K (research note quality-k2): WER and bytes on phone audio.

Measurement only: the product's `NUM_CODEBOOKS` (8) and the contract do not change. Each clip goes
the gateway's way (`kadem.eval --telephone`): 8 kHz, G.711 round trip, up to 24 kHz, Mimi with K
codebooks in contract payloads (4 frames, 11-bit codes bit-packed, `u8 n_frames` header), decoded,
then Whisper. G.711 and Opus 6 kbps rows are the reference. Bytes are payload bytes per 10 s of
speech; "hat üstü" adds the 9-byte binary frame header (contract 4.3) per payload.
WER is given plain, capped (at most one error per reference word in a clip, so a Whisper
repetition loop does not outweigh the rest) and capped per voice.

Listening files: for each `--listen` clip, `<voice>-<id>-g711.wav` and `<voice>-<id>-k<K>.wav`,
8 kHz as the far phone hears them.

Usage: uv run python scripts/eval_mimi_k.py --root ../kadem/recordings/eval --voices sahip,salih \
           --ks 8,12,16 --listen sahip/s03,salih/s21 --listen-out ../_output/kadem/listen/mimi
"""

from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

import numpy as np

from kadem.codecs import bitpack, neural, opus
from kadem.codecs.audio import SAMPLE_RATE, resample, to_float, to_int16
from kadem.codecs.stt import WHISPER_SR, default_backend
from kadem.codecs.telephony import PHONE_SAMPLE_RATE
from kadem.eval.__main__ import (
    find_recordings,
    from_phone,
    load_sentences,
    load_speech,
    resample_stream,
    to_phone,
)
from kadem.eval.metrics import normalize, word_errors
from kadem.gateway.fakephone import write_wav_8k

BIN_HEADER = 9  # binary frame header bytes (contract 4.3)

Heard = list[tuple[str, str, str]]  # (voice, reference, hypothesis) per clip


def wer(heard: Heard, voice: str | None = None, cap: bool = False) -> float:
    """Corpus WER; `cap` counts at most one error per reference word in a clip, so a Whisper
    repetition loop (a hypothesis many times the sentence) weighs no more than a lost clip."""
    errors = words = 0
    for v, ref, hyp in heard:
        if voice is None or v == voice:
            r = normalize(ref)
            e = word_errors(r, normalize(hyp))
            errors, words = errors + (min(e, len(r)) if cap else e), words + len(r)
    return errors / words if words else float("nan")


def mimi_round_trip(model: object, pcm: bytes, k: int) -> tuple[bytes, list[bytes]]:
    """Contract payloads with K codebooks, decoded back to 24 kHz PCM."""
    import torch

    device = next(model.parameters()).device  # type: ignore[attr-defined]
    step = neural.PAYLOAD_BYTES_PCM
    padded = pcm + bytes((-len(pcm)) % step)
    model.reset_streaming()  # type: ignore[attr-defined]
    audio = np.frombuffer(padded, dtype=np.int16).astype(np.float32) / 32768
    with torch.no_grad():
        codes = model.encode(torch.from_numpy(audio).to(device)[None, None])  # type: ignore[attr-defined]
    frames = codes[0].T.cpu().tolist()
    n = bitpack.FRAMES_PER_PAYLOAD
    payloads = [
        bitpack.pack_codes(frames[i : i + n], n_codebooks=k) for i in range(0, len(frames), n)
    ]
    model.reset_streaming()  # type: ignore[attr-defined]
    out = []
    for p in payloads:
        codes_k = bitpack.unpack_codes(p, n_codebooks=k)
        back = torch.tensor(codes_k, dtype=torch.long, device=device).T[None]
        with torch.no_grad():
            wave = model.decode(back)[0, 0].float().cpu().numpy()  # type: ignore[attr-defined]
        out.append((np.clip(wave, -1, 1) * 32767).astype(np.int16).tobytes())
    return b"".join(out), payloads


def opus_round_trip(pcm: bytes) -> tuple[bytes, list[bytes]]:
    step = opus.PACKET_BYTES_PCM * opus.PACKETS_PER_FRAME
    frames = opus.OpusEncoder().encode_frames(pcm + bytes(step + (-len(pcm)) % step))
    dec = opus.OpusDecoder()
    return b"".join(dec.decode_frame(f) for f in frames), frames


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--root", type=Path, default=Path("recordings/eval"))
    p.add_argument("--voices", help="comma-separated voice folders (default all)")
    p.add_argument("--ks", default="8,12,16")
    p.add_argument("--listen", default="", help="voice/id clips to write as WAV, comma separated")
    p.add_argument("--listen-out", type=Path, default=Path("recordings/listen-mimi"))
    args = p.parse_args()
    logging.basicConfig(level=logging.WARNING)

    sentences = load_sentences()
    voices = find_recordings(args.root, sentences)
    if args.voices:
        voices = {v: f for v, f in voices.items() if v in set(args.voices.split(","))}
    clips = [(v, sid, path) for v, files in voices.items() for sid, path in sorted(files.items())]
    if not clips:
        raise SystemExit(f"no recordings in {args.root}")
    listen = set(filter(None, args.listen.split(",")))
    if listen:
        args.listen_out.mkdir(parents=True, exist_ok=True)
    ks = [int(k) for k in args.ks.split(",")]

    whisper = default_backend()

    def hear(audio: np.ndarray, sr: int) -> str:
        return whisper.transcribe(resample(audio, sr, WHISPER_SR))[0]

    def phone_out(pcm24: bytes) -> np.ndarray:
        return resample_stream(to_float(pcm24), SAMPLE_RATE, PHONE_SAMPLE_RATE)

    prepared = []
    for voice, sid, path in clips:
        source, _ = to_phone(load_speech(path), SAMPLE_RATE)
        prepared.append((voice, sid, source, to_int16(from_phone(source, SAMPLE_RATE)).tobytes()))
    seconds = sum(s.size for _, _, s, _ in prepared) / PHONE_SAMPLE_RATE

    rows: list[tuple[str, float, float, Heard, str]] = []
    pairs = [(v, sentences[sid], hear(src, PHONE_SAMPLE_RATE)) for v, sid, src, _ in prepared]
    rows.append(("G.711 (kaynak)", 0.0, 0.0, pairs, "-"))
    for voice, sid, src, _ in prepared:
        if f"{voice}/{sid}" in listen:
            write_wav_8k(args.listen_out / f"{voice}-{sid}-g711.wav", to_int16(src).tobytes())

    pairs, nbytes, nframes = [], 0, 0
    for voice, sid, _, pcm in prepared:
        decoded, frames = opus_round_trip(pcm)
        nbytes, nframes = nbytes + sum(map(len, frames)), nframes + len(frames)
        pairs.append((voice, sentences[sid], hear(phone_out(decoded), PHONE_SAMPLE_RATE)))
    rows.append(("Opus 6 kbps", nbytes, nframes, pairs, "-"))

    for k in ks:
        neural.NUM_CODEBOOKS = k  # read by load_mimi at call time; measurement only
        model = neural.load_mimi()
        pairs, nbytes, nframes, started = [], 0, 0, time.monotonic()
        for voice, sid, _, pcm in prepared:
            decoded, payloads = mimi_round_trip(model, pcm, k)
            nbytes, nframes = nbytes + sum(map(len, payloads)), nframes + len(payloads)
            heard = phone_out(decoded)
            pairs.append((voice, sentences[sid], hear(heard, PHONE_SAMPLE_RATE)))
            if f"{voice}/{sid}" in listen:
                write_wav_8k(args.listen_out / f"{voice}-{sid}-k{k}.wav", to_int16(heard).tobytes())
        rtf = f"{(time.monotonic() - started) / seconds:.2f}"
        rows.append((f"Mimi K={k}", nbytes, nframes, pairs, rtf))

    print(f"{len(prepared)} klip, {seconds:.0f} s konuşma ({', '.join(voices)})\n")
    per = " | ".join(f"WER {v} (tavanlı)" for v in voices)
    print(f"| ses | yük B/10 s | yük kbps | hat üstü kbps | WER | WER tavanlı | {per} | süre/ses |")
    print("|---|---|---|---|---|---|" + "---|" * len(voices) + "---|")
    for name, b, n, heard, rtf in rows:
        cells = f"{wer(heard) * 100:.1f} % | {wer(heard, cap=True) * 100:.1f} % | " + " | ".join(
            f"{wer(heard, v, cap=True) * 100:.1f} %" for v in voices
        )
        if name.startswith("G.711"):
            print(f"| {name} | 80 000 | 64 | 64 | {cells} | - |")
            continue
        kbps, wire = b * 8 / seconds / 1000, (b + n * BIN_HEADER) * 8 / seconds / 1000
        print(f"| {name} | {b / seconds * 10:,.0f} | {kbps:.2f} | {wire:.2f} | {cells} | {rtf} |")
    if listen:
        print(f"\nWAV: {args.listen_out.resolve()}")


if __name__ == "__main__":
    main()
