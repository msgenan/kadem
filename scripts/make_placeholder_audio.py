"""Render placeholder WAVs for the scenario callers with Piper (tr_TR-dfki-medium).

Usage: uv run python scripts/make_placeholder_audio.py [--force]
Writes 24 kHz mono 16-bit WAVs to the `audio` path of each caller (recordings/, not in git).
Real recordings of our own voices replace these later (M4).
"""

import argparse
import json
import sys
import wave
from pathlib import Path

import numpy as np
from huggingface_hub import hf_hub_download

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = ROOT / "data" / "scenario" / "callers.json"
VOICE = "tr/tr_TR/dfki/medium/tr_TR-dfki-medium.onnx"
TARGET_RATE = 24_000  # contract section 2


def ascii_path(path: Path) -> str:
    """espeak-ng cannot open paths with non-ASCII characters on Windows; use the 8.3 short name."""
    if sys.platform == "win32":
        import ctypes

        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf)):
            return buf.value
    return str(path)


def resample(audio: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate:
        return audio
    n = round(len(audio) * dst_rate / src_rate)
    x = np.linspace(0, len(audio) - 1, n)
    return np.interp(x, np.arange(len(audio)), audio.astype(np.float32))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="overwrite existing WAVs")
    args = parser.parse_args()

    # optional "models" extra; CI does not install it
    import piper  # pyright: ignore[reportMissingImports]
    from piper import PiperVoice  # pyright: ignore[reportMissingImports]

    model = Path(hf_hub_download("rhasspy/piper-voices", VOICE))
    config = Path(hf_hub_download("rhasspy/piper-voices", VOICE + ".json"))
    voice = PiperVoice.load(
        ascii_path(model),
        config_path=ascii_path(config),
        espeak_data_dir=ascii_path(Path(str(piper.__file__)).parent / "espeak-ng-data"),
    )
    src_rate = voice.config.sample_rate

    callers = json.loads(SCENARIO.read_text(encoding="utf-8"))
    for caller in callers:
        out = ROOT / caller["audio"]
        if out.exists() and not args.force:
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        pcm = np.concatenate(
            [chunk.audio_int16_array for chunk in voice.synthesize(caller["text"])]
        )
        pcm = np.clip(resample(pcm, src_rate, TARGET_RATE), -32768, 32767).astype("<i2")
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(TARGET_RATE)
            w.writeframes(pcm.tobytes())
        print(f"{caller['id']}: {len(pcm) / TARGET_RATE:.1f} s -> {caller['audio']}")


if __name__ == "__main__":
    main()
