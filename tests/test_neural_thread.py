"""Mimi encode/decode must work from a thread other than the one that loaded the model (#55).

Needs the `models` extra and the Mimi weights in the Hugging Face cache; skipped otherwise.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

import numpy as np
import pytest

pytest.importorskip("torch")
pytest.importorskip("moshi")


def _run_in_thread[T](fn: Callable[[], T]) -> T:
    value: list[T] = []
    error: list[BaseException] = []

    def target() -> None:
        try:
            value.append(fn())
        except BaseException as exc:  # surface the worker error in the test thread
            error.append(exc)

    t = threading.Thread(target=target)
    t.start()
    t.join(timeout=120)
    assert not t.is_alive(), "worker thread did not finish within 120 s"
    if error:
        raise error[0]
    return value[0]


def test_encode_decode_from_other_thread() -> None:
    from huggingface_hub import hf_hub_download

    from kadem.codecs.neural import (
        MIMI_REPO,
        MIMI_WEIGHTS,
        PAYLOAD_BYTES_PCM,
        MimiDecoder,
        MimiEncoder,
        load_mimi,
    )

    try:
        hf_hub_download(MIMI_REPO, MIMI_WEIGHTS, local_files_only=True)
    except Exception:
        pytest.skip("Mimi weights not in the Hugging Face cache")

    enc = MimiEncoder(model=load_mimi("cpu"))
    dec = MimiDecoder(model=load_mimi("cpu"))
    t = np.arange(PAYLOAD_BYTES_PCM // 2) / 24_000
    pcm = (np.sin(2 * np.pi * 220 * t) * 8000).astype(np.int16).tobytes()

    payloads = _run_in_thread(lambda: enc.encode_frames(pcm))
    assert len(payloads) == 1
    out = _run_in_thread(lambda: dec.decode_frame(payloads[0]))
    assert len(out) == PAYLOAD_BYTES_PCM
