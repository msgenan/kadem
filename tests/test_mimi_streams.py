"""Two concurrent tier-2 streams on pooled Mimi models give the same bytes as alone (#81).

Needs the `models` extra and the Mimi weights in the Hugging Face cache; skipped otherwise (CI).
"""

from __future__ import annotations

import numpy as np
import pytest

from kadem.gateway.mimi_pool import MimiPool

pytest.importorskip("torch")
pytest.importorskip("moshi")


def _tone(freq: float, payloads: int) -> bytes:
    from kadem.codecs.neural import PAYLOAD_BYTES_PCM, SAMPLE_RATE

    t = np.arange(payloads * PAYLOAD_BYTES_PCM // 2) / SAMPLE_RATE
    wave = np.sin(2 * np.pi * freq * t) * np.sin(2 * np.pi * 1.5 * t)  # some movement over time
    return (wave * 9000).astype(np.int16).tobytes()


def _chunks(pcm: bytes) -> list[bytes]:
    from kadem.codecs.neural import PAYLOAD_BYTES_PCM

    return [pcm[i : i + PAYLOAD_BYTES_PCM] for i in range(0, len(pcm), PAYLOAD_BYTES_PCM)]


@pytest.fixture(scope="module")
def pool() -> MimiPool:
    from huggingface_hub import hf_hub_download

    from kadem.codecs.neural import MIMI_REPO, MIMI_WEIGHTS, load_mimi

    try:
        hf_hub_download(MIMI_REPO, MIMI_WEIGHTS, local_files_only=True)
    except Exception:
        pytest.skip("Mimi weights not in the Hugging Face cache")
    return MimiPool(2, load=lambda: load_mimi("cpu"))


def _encode_alone(pool: MimiPool, pcm: bytes) -> list[bytes]:
    from kadem.codecs.neural import MimiEncoder

    model = pool.acquire()
    assert model is not None
    try:
        enc = MimiEncoder(model=model)
        return [p for chunk in _chunks(pcm) for p in enc.encode_frames(chunk)]
    finally:
        pool.release(model)


def _decode_alone(pool: MimiPool, payloads: list[bytes]) -> list[bytes]:
    from kadem.codecs.neural import MimiDecoder

    model = pool.acquire()
    assert model is not None
    try:
        dec = MimiDecoder(model=model)
        return [dec.decode_frame(p) for p in payloads]
    finally:
        pool.release(model)


def test_two_interleaved_streams_encode_and_decode_like_alone(pool: MimiPool) -> None:
    from kadem.codecs.neural import MimiDecoder, MimiEncoder

    a, b = _tone(220, 4), _tone(530, 4)
    alone_a, alone_b = _encode_alone(pool, a), _encode_alone(pool, b)
    assert len(alone_a) == len(alone_b) == 4
    assert alone_a != alone_b

    ma, mb = pool.acquire(), pool.acquire()
    assert ma is not None and mb is not None and ma is not mb
    try:
        enc_a, enc_b = MimiEncoder(model=ma), MimiEncoder(model=mb)
        got_a: list[bytes] = []
        got_b: list[bytes] = []
        for ca, cb in zip(_chunks(a), _chunks(b), strict=True):
            got_a += enc_a.encode_frames(ca)
            got_b += enc_b.encode_frames(cb)
    finally:
        pool.release(ma)
        pool.release(mb)
    assert got_a == alone_a
    assert got_b == alone_b

    pcm_a, pcm_b = _decode_alone(pool, alone_a), _decode_alone(pool, alone_b)
    ma, mb = pool.acquire(), pool.acquire()
    assert ma is not None and mb is not None
    try:
        dec_a, dec_b = MimiDecoder(model=ma), MimiDecoder(model=mb)
        out_a: list[bytes] = []
        out_b: list[bytes] = []
        for pa, pb in zip(alone_a, alone_b, strict=True):
            out_a.append(dec_a.decode_frame(pa))
            out_b.append(dec_b.decode_frame(pb))
    finally:
        pool.release(ma)
        pool.release(mb)
    assert out_a == pcm_a
    assert out_b == pcm_b
