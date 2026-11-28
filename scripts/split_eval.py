# pyright: reportMissingImports=false
"""Cut one phone recording of the eval sentences into recordings/eval/<voice>/sNN.wav (#17).

    uv run python scripts/split_eval.py <recording> --voice <name> --sentences s01-s20 [--force]

The speaker reads their sentences of data/eval/sentences.json (`--sentences`, an id range) in one
take; a sentence read badly can simply be read again. The file is decoded with PyAV (its bundled
FFmpeg, so no ffmpeg binary is needed, on macOS or Windows), Whisper hears the whole file once
with word timestamps, each sentence is found as the run of words most like it (the best reading
wins), and the clips are written as 24 kHz mono 16-bit WAV for `python -m kadem.eval`. Speech
that matches nothing and sentences with no reading are reported. Pure logic: kadem.eval.split.
"""

from __future__ import annotations

import argparse
import contextlib
import sys
from pathlib import Path

import numpy as np

from kadem.codecs.audio import SAMPLE_RATE, resample, to_int16
from kadem.eval.__main__ import RECORDINGS, SENTENCES, load_sentences
from kadem.eval.split import align_words, clip_bounds, pick_sentences, voice_folder

ROOT = Path(__file__).resolve().parents[1]
UNMATCHED_WORDS = 3  # a shorter stretch of words outside every sentence is not reported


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


def transcribe(audio: np.ndarray) -> tuple[list[str], list[float], list[float]]:
    """Words Whisper hears in the whole recording, with start and end seconds."""
    with contextlib.suppress(ImportError):
        import torch  # noqa: F401  # first, so the CUDA DLLs are found before faster-whisper
    from kadem.codecs.stt import WHISPER_SR, default_backend

    _, words = default_backend().transcribe(resample(audio, SAMPLE_RATE, WHISPER_SR))
    return [w.text for w in words], [w.start for w in words], [w.end for w in words]


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("recording", type=Path, help="telefonla alınmış tek kayıt (m4a, opus, wav, ...)")
    p.add_argument("--voice", required=True, help="konuşmacı adı, örn. sahip ya da salih")
    p.add_argument(
        "--sentences", required=True, help="bu konuşmacının okuduğu cümleler, örn. s01-s20"
    )
    p.add_argument(
        "--force", action="store_true", help="bu sesin eski WAV'larını silip yeniden yaz"
    )
    args = p.parse_args(argv)

    try:
        folder = ROOT / voice_folder(RECORDINGS, args.voice)
        sentences = pick_sentences(load_sentences(ROOT / SENTENCES), args.sentences)
    except ValueError as e:
        sys.exit(f"hata: {e}")
    if not args.recording.is_file():
        sys.exit(f"hata: {args.recording} bulunamadı")
    old = [folder / f"{sid}.wav" for sid in sentences if (folder / f"{sid}.wav").is_file()]
    if old and not args.force:
        sys.exit(f"hata: {folder} içinde {len(old)} eski kayıt var; üzerine yazmak için --force")

    from av.error import FFmpegError

    try:
        audio = decode(args.recording)
    except FFmpegError as e:
        sys.exit(f"hata: {args.recording} ses olarak okunamadı ({e})")
    total_s = audio.size / SAMPLE_RATE
    print(f"{total_s:.0f} sn ses, Whisper çeviriyor...")
    words, starts, ends = transcribe(audio)
    if not words:
        sys.exit("hata: kayıtta konuşma bulunamadı")
    matches = align_words(words, sentences)
    print(f"{len(words)} kelime duyuldu.")

    import soundfile as sf

    for f in old:
        f.unlink()
    folder.mkdir(parents=True, exist_ok=True)
    cursor = 0
    for m in [*matches, None]:
        stop = len(words) if m is None else m.first
        if stop - cursor >= UNMATCHED_WORDS:
            print(f"  {starts[cursor]:6.1f} sn  --  eşleşmedi: {' '.join(words[cursor:stop])}")
        if m is None:
            break
        lo, hi = clip_bounds(starts, ends, m, total_s)
        clip = audio[int(lo * SAMPLE_RATE) : int(hi * SAMPLE_RATE)]
        sf.write(folder / f"{m.sentence_id}.wav", to_int16(clip), SAMPLE_RATE, subtype="PCM_16")
        heard = " ".join(words[m.first : m.last + 1])
        print(f"  {lo:6.1f} sn  {m.sentence_id} %{m.score * 100:.0f}: {heard}")
        cursor = m.last + 1

    missing = [sid for sid in sentences if sid not in {m.sentence_id for m in matches}]
    print(f"\n{len(matches)}/{len(sentences)} cümle yazıldı: {folder.relative_to(ROOT)}")
    if missing:
        print(f"Eksik cümleler: {', '.join(missing)} (tekrar okuyup kaydı yeniden verin)")
    print(f"Sıradaki adım: uv run python -m kadem.eval --voices {args.voice}")


if __name__ == "__main__":
    main()
