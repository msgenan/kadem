"""Download every model Kadem needs into the local Hugging Face cache.

Usage: uv run python scripts/fetch_models.py [--skip-whisper]
Picks the Whisper build for this machine: MLX on macOS, CTranslate2 (faster-whisper) elsewhere.
"""

import argparse
import sys

from huggingface_hub import hf_hub_download, snapshot_download

MIMI = ("kyutai/moshiko-pytorch-bf16", "tokenizer-e351c8d8-checkpoint125.safetensors")
ENCODEC = "facebook/encodec_24khz"  # fallback for tier 2 if Mimi is poor in Turkish
PIPER_VOICES = ("tr_TR-dfki-medium", "tr_TR-fahrettin-medium")
WHISPER_MLX = "mlx-community/whisper-large-v3-turbo"
WHISPER_CT2 = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-whisper", action="store_true")
    args = parser.parse_args()

    print("Mimi:", hf_hub_download(*MIMI))
    print("EnCodec:", snapshot_download(ENCODEC))
    for voice in PIPER_VOICES:
        speaker = voice.split("-")[1]
        base = f"tr/tr_TR/{speaker}/medium/{voice}.onnx"
        for name in (base, base + ".json"):
            print("Piper:", hf_hub_download("rhasspy/piper-voices", name))
    if not args.skip_whisper:
        repo = WHISPER_MLX if sys.platform == "darwin" else WHISPER_CT2
        print("Whisper:", snapshot_download(repo))


if __name__ == "__main__":
    main()
