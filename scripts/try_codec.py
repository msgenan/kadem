# pyright: reportMissingImports=false
"""Issue #1: run a Turkish recording through the tier-2 candidates and compare.

Writes <name>.mimi.wav and <name>.encodec.wav next to the input and, with --transcribe,
prints what Whisper hears in each version plus the word error rate against the original.

Usage: uv run python scripts/try_codec.py recordings/ornek.wav [--transcribe]
"""

import argparse
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from fetch_models import MIMI

SR = 24_000


def load_24k_mono(path: Path) -> np.ndarray:
    audio, sr = sf.read(path, dtype="float32", always_2d=True)
    mono = audio.mean(axis=1)
    if sr != SR:
        n_out = round(len(mono) * SR / sr)
        mono = np.interp(np.linspace(0, len(mono) - 1, n_out), np.arange(len(mono)), mono)
    return mono.astype(np.float32)


def trim_silence(audio: np.ndarray, threshold: float = 0.05, pad_s: float = 0.2) -> np.ndarray:
    """Cut leading/trailing silence: Whisper invents text ("Altyazı M.K.") on silent stretches."""
    win = SR // 50
    rms = np.sqrt(np.convolve(audio**2, np.ones(win) / win, mode="same"))
    voiced = np.flatnonzero(rms > threshold)
    if voiced.size == 0:
        return audio
    pad = int(pad_s * SR)
    return audio[max(0, voiced[0] - pad) : voiced[-1] + pad]


def run_mimi(audio: np.ndarray) -> tuple[np.ndarray, float]:
    import torch
    from huggingface_hub import hf_hub_download
    from moshi.models import loaders

    mimi = loaders.get_mimi(hf_hub_download(*MIMI), device="cpu")
    mimi.set_num_codebooks(8)
    frame = int(mimi.frame_size)
    padded = np.pad(audio, (0, -len(audio) % frame))
    with torch.no_grad():
        codes = mimi.encode(torch.from_numpy(padded)[None, None])
        out = mimi.decode(codes)[0, 0].numpy()
    n_codebooks, n_frames = codes.shape[1], codes.shape[2]
    kbps = n_codebooks * 11 * n_frames / (len(padded) / SR) / 1000
    return out[: len(audio)], kbps


def run_encodec(audio: np.ndarray) -> tuple[np.ndarray, float]:
    import torch
    from transformers import EncodecModel

    model = EncodecModel.from_pretrained("facebook/encodec_24khz").eval()
    with torch.no_grad():
        encoded: Any = model.encode(torch.from_numpy(audio)[None, None], bandwidth=1.5)
        out = model.decode(encoded.audio_codes, encoded.audio_scales)[0][0, 0].numpy()
    return out[: len(audio)], 1.5


def transcribe(path: Path) -> str:
    import mlx_whisper

    result = mlx_whisper.transcribe(
        str(path),
        path_or_hf_repo="mlx-community/whisper-large-v3-turbo",
        language="tr",
        condition_on_previous_text=False,
    )
    return str(result["text"]).strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path)
    parser.add_argument("--transcribe", action="store_true")
    parser.add_argument("--reference", help="text read aloud (default: Whisper on the original)")
    args = parser.parse_args()

    audio = trim_silence(load_24k_mono(args.wav))
    trimmed = args.wav.with_suffix(".trim.wav")
    sf.write(trimmed, audio, SR)
    print(f"input: {len(audio) / SR:.1f} s")
    outputs = {"original": trimmed}
    for name, fn in (("mimi", run_mimi), ("encodec", run_encodec)):
        out, kbps = fn(audio)
        path = args.wav.with_suffix(f".{name}.wav")
        sf.write(path, out, SR)
        outputs[name] = path
        print(f"{name}: {kbps:.2f} kbps -> {path}")

    if args.transcribe:
        import jiwer

        reference = args.reference or transcribe(args.wav)
        norm = jiwer.Compose(
            [
                jiwer.ToLowerCase(),
                jiwer.RemovePunctuation(),
                jiwer.RemoveMultipleSpaces(),
                jiwer.Strip(),
            ]
        )
        for name, path in outputs.items():
            text = transcribe(path)
            wer = jiwer.wer(norm(reference), norm(text))
            print(f"\n[{name}] WER {wer:.0%}\n{text}")


if __name__ == "__main__":
    main()
