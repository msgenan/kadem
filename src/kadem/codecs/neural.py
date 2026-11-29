# pyright: reportMissingImports=false
"""Tier 2 codec: Mimi neural codec, streaming (contract sections 2 and 3).

Audio is PCM s16le, mono, 24 kHz. Mimi turns every 80 ms (1920 samples) into K codes of 11 bits,
K the codebooks the model is loaded with (8 by default). One contract frame payload is
`FRAMES_PER_PAYLOAD` Mimi frames (320 ms) packed by `kadem.codecs.bitpack`: 45 bytes (1.125
kbps) with 8 codebooks, 89 bytes (2.225 kbps) with 16. The first codebooks of a larger K are the
same codes (residual quantization), so an encoder can send fewer than it computes
(`MimiEncoder.codebooks`), and a decoder decodes whatever K a payload carries (#174).

Encoder and decoder each hold their own model in streaming mode, so they keep state across calls
like `OpusEncoder`/`OpusDecoder`. `torch` and `moshi` are optional extras, imported only when a
model is built.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from importlib.util import find_spec
from typing import Any

import numpy as np

from kadem.codecs.bitpack import FRAMES_PER_PAYLOAD, NUM_CODEBOOKS, pack_codes, unpack_codes

SAMPLE_RATE = 24_000
FRAME_SAMPLES = 1920  # 80 ms
FRAME_BYTES_PCM = FRAME_SAMPLES * 2
PAYLOAD_BYTES_PCM = FRAME_BYTES_PCM * FRAMES_PER_PAYLOAD  # 320 ms of PCM per tier-2 frame
MIMI_REPO = "kyutai/moshiko-pytorch-bf16"
MIMI_WEIGHTS = "tokenizer-e351c8d8-checkpoint125.safetensors"

_eager_lock = threading.Lock()
_eager_users = 0
_eager_cm: AbstractContextManager[Any] | None = None


def default_device() -> str:
    """CUDA when present (Windows RTX), otherwise CPU (on Apple Silicon CPU beats MPS here)."""
    import torch

    return "cuda" if torch.cuda.is_available() else "cpu"


def needs_eager(device: Any) -> bool:
    """True when moshi's `torch.compile` cannot work: CUDA without Triton (Windows wheels)."""
    return getattr(device, "type", str(device)) == "cuda" and find_spec("triton") is None


def compile_guard(device: Any) -> AbstractContextManager[Any]:
    """Context that runs moshi eagerly where compiling is impossible, else does nothing.

    Unlike the `NO_TORCH_COMPILE` env var (read when moshi is imported) this works even if moshi
    was already loaded by someone else.
    """
    return _eager() if needs_eager(device) else nullcontext()


@contextmanager
def _eager() -> Iterator[None]:
    """moshi's `no_compile()` flag is process-wide, so threads share it through a refcount.

    A plain per-thread `with no_compile()` would let one thread's exit re-enable compiling while
    another thread (say the decoder next to the encoder) is still inside its call.
    """
    global _eager_users, _eager_cm
    from moshi.utils.compile import no_compile

    with _eager_lock:
        if _eager_users == 0:
            cm: AbstractContextManager[Any] = no_compile()
            cm.__enter__()
            _eager_cm = cm
        _eager_users += 1
    try:
        yield
    finally:
        with _eager_lock:
            _eager_users -= 1
            if _eager_users == 0 and _eager_cm is not None:
                _eager_cm.__exit__(None, None, None)
                _eager_cm = None


def load_mimi(device: str | None = None, num_codebooks: int = NUM_CODEBOOKS) -> Any:
    """Load Mimi from the Hugging Face cache (see `scripts/fetch_models.py`) in streaming mode.

    `num_codebooks` is how many codes the model's encoder computes per frame; decoding takes any
    count up to 32 whatever it is.
    """
    import torch
    from huggingface_hub import hf_hub_download
    from moshi.models import loaders

    torch.set_grad_enabled(False)
    device = device or default_device()
    model = loaders.get_mimi(
        hf_hub_download(MIMI_REPO, MIMI_WEIGHTS),
        device=device,
        num_codebooks=num_codebooks,
    )
    if int(model.frame_size) != FRAME_SAMPLES:
        raise RuntimeError(f"unexpected Mimi frame size {model.frame_size}")
    if torch.device(device).type == "cuda":
        _disable_cuda_graphs()
    model.streaming_forever(1)
    return model


def _disable_cuda_graphs() -> None:
    """Turn off moshi's CUDA graphs for the whole process (#122).

    Capturing a graph is not thread-safe: two Mimi streams on CUDA (a gateway's encoder and
    decoder, or two calls) break each other's capture with `cudaErrorStreamCaptureInvalidated`.
    Without graphs four streams still run at RTF < 0.4 on an RTX 3050. Same effect as
    `NO_CUDA_GRAPH=1`, without depending on the environment. CPU and Apple Silicon never use
    CUDA graphs, so their behaviour does not change.
    """
    import moshi.utils.compile as moshi_compile

    moshi_compile._disable_cuda_graph = True


class MimiEncoder:
    """Buffers PCM of any length and emits tier-2 payloads of `FRAMES_PER_PAYLOAD` Mimi frames.

    Each payload carries the first `codebooks` codes of every frame; the caller may change it at
    any time (at most what the model computes), and it applies from the next payload on.
    """

    def __init__(
        self, device: str | None = None, model: Any = None, codebooks: int = NUM_CODEBOOKS
    ) -> None:
        self._model = model if model is not None else load_mimi(device)
        self._device = next(self._model.parameters()).device
        self._buf = bytearray()
        self._pending: list[list[int]] = []
        self.codebooks = codebooks

    def encode(self, pcm: bytes) -> list[list[int]]:
        """Feed PCM s16le mono 24 kHz; return the model's codes per Mimi frame completed now."""
        import torch

        self._buf += pcm
        n = len(self._buf) // FRAME_BYTES_PCM
        if n == 0:
            return []
        chunk = bytes(self._buf[: n * FRAME_BYTES_PCM])
        del self._buf[: n * FRAME_BYTES_PCM]
        audio = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768.0
        x = torch.from_numpy(audio).to(self._device)[None, None]
        # no_grad per call: set_grad_enabled in load_mimi only covers the loading thread (#55).
        with torch.no_grad(), compile_guard(self._device):
            codes = self._model.encode(x)  # [1, K, n]
        return codes[0].T.cpu().tolist()

    def encode_frames(self, pcm: bytes) -> list[bytes]:
        """Like `encode`, but groups frames into contract payloads; leftovers wait for later."""
        self._pending.extend(self.encode(pcm))
        payloads: list[bytes] = []
        k = self.codebooks
        while len(self._pending) >= FRAMES_PER_PAYLOAD:
            payloads.append(pack_codes([f[:k] for f in self._pending[:FRAMES_PER_PAYLOAD]], k))
            del self._pending[:FRAMES_PER_PAYLOAD]
        return payloads


class MimiDecoder:
    """Decodes one tier-2 payload to PCM s16le mono 24 kHz (1920 samples per Mimi frame).

    The payload's codebook count is read from its length, so payloads of different K can follow
    each other in one stream.
    """

    def __init__(self, device: str | None = None, model: Any = None) -> None:
        self._model = model if model is not None else load_mimi(device)
        self._device = next(self._model.parameters()).device

    def decode_codes(self, frames: list[list[int]]) -> bytes:
        import torch

        codes = torch.tensor(frames, dtype=torch.long, device=self._device).T[None]  # [1, K, n]
        with torch.no_grad(), compile_guard(self._device):
            audio = self._model.decode(codes)[0, 0].float().cpu().numpy()
        return (np.clip(audio, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()

    def decode_frame(self, payload: bytes) -> bytes:
        return self.decode_codes(unpack_codes(payload))
