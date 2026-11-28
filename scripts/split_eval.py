# pyright: reportMissingImports=false
"""Cut one phone recording of the 20 eval sentences into recordings/eval/<voice>/sNN.wav (#17).

    uv run python scripts/split_eval.py <recording> --voice <name> [--gap 1.0] [--force]

The speaker reads data/eval/sentences.json in one take, with about 2 s of silence between
sentences; a sentence read badly can simply be read again after a pause. The file is decoded
with PyAV (its bundled FFmpeg, so no ffmpeg binary is needed, on macOS or Windows), split on
silence, each piece goes through Whisper and is matched to its sentence (the best reading wins),
and the clips are written as 24 kHz mono 16-bit WAV for `python -m kadem.eval`. Pieces that
match nothing and sentences with no reading are reported. Pure logic: kadem.eval.split.
"""

from __future__ import annotations

import argparse
import contextlib
import sys
from pathlib import Path

import numpy as np

from kadem.codecs.audio import SAMPLE_RATE, resample, to_int16
from kadem.eval.__main__ import RECORDINGS, SENTENCES, load_sentences
from kadem.eval.split import (
    GAP_S,
    MATCH_THRESHOLD,
    match_segments,
    split_on_silence,
    text_score,
    voice_folder,
)

ROOT = Path(__file__).resolve().parents[1]


def decode(path: Path) -> np.ndarray:
    """Any audio file PyAV reads (m4a, wav, mp3, ogg...) as float32 mono at 24 kHz."""
    import av

    parts: list[np.ndarray] = []
    with av.open(str(path)) as container:
        resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(audio=0):
            parts += [f.to_ndarray().reshape(-1) for f in resampler.resample(frame)]
        parts += [f.to_ndarray().reshape(-1) for f in resampler.resample(None)]
    return np.concatenate(parts).astype(np.float32) if parts else np.zeros(0, np.float32)


def transcribe(pieces: list[np.ndarray]) -> list[str]:
    with contextlib.suppress(ImportError):
        import torch  # noqa: F401  # first, so the CUDA DLLs are found before faster-whisper
    from kadem.codecs.stt import WHISPER_SR, default_backend, is_hallucination

    whisper = default_backend()
    texts: list[str] = []
    for i, piece in enumerate(pieces, 1):
        text = " ".join(whisper.transcribe(resample(piece, SAMPLE_RATE, WHISPER_SR))[0].split())
        texts.append("" if is_hallucination(text) else text)
        print(f"  {i}/{len(pieces)} çevrildi", end="\r", flush=True)
    print()
    return texts


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("recording", type=Path, help="telefonla alınmış tek kayıt (m4a, wav, ...)")
    p.add_argument("--voice", required=True, help="konuşmacı adı, örn. sahip ya da salih")
    p.add_argument(
        "--gap", type=float, default=GAP_S, help="cümleleri ayıran en kısa sessizlik (sn)"
    )
    p.add_argument(
        "--force", action="store_true", help="bu sesin eski WAV'larını silip yeniden yaz"
    )
    args = p.parse_args(argv)

    try:
        folder = ROOT / voice_folder(RECORDINGS, args.voice)
    except ValueError as e:
        sys.exit(f"hata: {e}")
    if not args.recording.is_file():
        sys.exit(f"hata: {args.recording} bulunamadı")
    sentences = load_sentences(ROOT / SENTENCES)
    old = [folder / f"{sid}.wav" for sid in sentences if (folder / f"{sid}.wav").is_file()]
    if old and not args.force:
        sys.exit(f"hata: {folder} içinde {len(old)} eski kayıt var; üzerine yazmak için --force")

    from av.error import FFmpegError

    try:
        audio = decode(args.recording)
    except FFmpegError as e:
        sys.exit(f"hata: {args.recording} ses olarak okunamadı ({e})")
    segments = split_on_silence(audio, SAMPLE_RATE, gap_s=args.gap)
    print(f"{audio.size / SAMPLE_RATE:.0f} sn ses, {len(segments)} parça bulundu.")
    if not segments:
        sys.exit("hata: kayıtta konuşma bulunamadı")
    texts = transcribe([audio[s.start : s.end] for s in segments])
    matches = match_segments(texts, sentences)

    import soundfile as sf

    for f in old:
        f.unlink()
    folder.mkdir(parents=True, exist_ok=True)
    owner = {i: m for m in matches for i in range(m.first, m.last + 1)}
    for i, (seg, text) in enumerate(zip(segments, texts, strict=True)):
        at = f"{seg.start / SAMPLE_RATE:6.1f} sn"
        m = owner.get(i)
        if m is None:
            best = max(sentences, key=lambda sid: text_score(sentences[sid], text))
            why = (
                f"{best} yeniden okunmuş, iyisi alındı"
                if best in {x.sentence_id for x in matches}
                and text_score(sentences[best], text) >= MATCH_THRESHOLD
                else "eşleşmedi"
            )
            print(f"  [{i + 1:2d}] {at}  --  {why}: {text or '(konuşma yok)'}")
            continue
        if i == m.first:
            clip = audio[seg.start : segments[m.last].end]
            sf.write(folder / f"{m.sentence_id}.wav", to_int16(clip), SAMPLE_RATE, subtype="PCM_16")
        joined = " (sonraki parçayla birleşik)" if m.last > m.first and i == m.first else ""
        print(f"  [{i + 1:2d}] {at}  {m.sentence_id} %{m.score * 100:.0f}{joined}: {text}")

    missing = [sid for sid in sentences if sid not in {m.sentence_id for m in matches}]
    print(f"\n{len(matches)}/{len(sentences)} cümle yazıldı: {folder.relative_to(ROOT)}")
    if missing:
        print(f"Eksik cümleler: {', '.join(missing)} (tekrar okuyup kaydı yeniden verin)")
    print(f"Sıradaki adım: uv run python -m kadem.eval --voices {args.voice}")


if __name__ == "__main__":
    main()
