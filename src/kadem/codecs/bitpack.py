"""Tier 2 payload layout (contract section 3): `u8 n_frames` + bit-packed Mimi codes.

Each Mimi frame (80 ms) carries K codes of `CODE_BITS` bits: K = `NUM_CODEBOOKS` (8, the floor
that admission reserves) or more, up to `MAX_CODEBOOKS` (the gateway sends `WIDE_CODEBOOKS` = 16
while the link carries it, #174). Codes are written frame by frame, codebook 0 first, each code
most significant bit first. The bit stream is zero-padded to a whole byte (with 8 × 11 bits a
frame is exactly 11 bytes, so there is no padding by default). K is not signalled: the receiver
reads it from the payload's length (`codebooks_in`), which is unique for each K because one more
codebook adds more than a byte.

Pure Python: no numpy, torch or moshi, so this is tested in CI.
"""

from __future__ import annotations

from collections.abc import Sequence

NUM_CODEBOOKS = 8  # the floor
WIDE_CODEBOOKS = 16  # the gateway's tier 2 while the link carries it (#174)
MAX_CODEBOOKS = 32  # what the Mimi weights hold
CODE_BITS = 11
FRAMES_PER_PAYLOAD = 4  # 4 × 80 ms = 320 ms
FRAME_MS = 80


def payload_size(n_frames: int, n_codebooks: int = NUM_CODEBOOKS, bits: int = CODE_BITS) -> int:
    """Bytes of one payload holding `n_frames` frames, including the `u8 n_frames` header."""
    return 1 + (n_frames * n_codebooks * bits + 7) // 8


def codebooks_in(payload: bytes, bits: int = CODE_BITS) -> int:
    """The codebooks per frame (K) of a tier-2 payload, from its length and `n_frames`."""
    if not payload:
        raise ValueError("empty tier-2 payload")
    n_frames = payload[0]
    if n_frames == 0:
        raise ValueError("tier-2 payload has n_frames 0")
    k = (len(payload) - 1) * 8 // (n_frames * bits)
    if not NUM_CODEBOOKS <= k <= MAX_CODEBOOKS or payload_size(n_frames, k, bits) != len(payload):
        raise ValueError(f"tier-2 payload of {len(payload)} bytes fits no codebook count")
    return k


def pack_codes(
    frames: Sequence[Sequence[int]], n_codebooks: int = NUM_CODEBOOKS, bits: int = CODE_BITS
) -> bytes:
    """Pack `frames[i][k]` (frame i, codebook k) into one tier-2 payload."""
    if not 0 < len(frames) <= 255:
        raise ValueError(f"n_frames must be 1..255, got {len(frames)}")
    limit = 1 << bits
    acc = 0
    n_bits = 0
    for frame in frames:
        if len(frame) != n_codebooks:
            raise ValueError(f"expected {n_codebooks} codes per frame, got {len(frame)}")
        for code in frame:
            if not 0 <= code < limit:
                raise ValueError(f"code {code} does not fit in {bits} bits")
            acc = (acc << bits) | code
            n_bits += bits
    pad = -n_bits % 8
    body = (acc << pad).to_bytes((n_bits + pad) // 8, "big")
    return bytes([len(frames)]) + body


def unpack_codes(
    payload: bytes, n_codebooks: int | None = None, bits: int = CODE_BITS
) -> list[list[int]]:
    """Inverse of `pack_codes`: returns `frames[i][k]`; K from the length unless given."""
    if not payload:
        raise ValueError("empty tier-2 payload")
    n_frames = payload[0]
    if n_frames == 0:
        raise ValueError("tier-2 payload has n_frames 0")
    if n_codebooks is None:
        n_codebooks = codebooks_in(payload, bits)
    expected = payload_size(n_frames, n_codebooks, bits)
    if len(payload) != expected:
        raise ValueError(f"tier-2 payload is {len(payload)} bytes, expected {expected}")
    n_bits = n_frames * n_codebooks * bits
    acc = int.from_bytes(payload[1:], "big") >> (-n_bits % 8)
    mask = (1 << bits) - 1
    codes = [
        (acc >> (bits * (n_frames * n_codebooks - 1 - j))) & mask
        for j in range(n_frames * n_codebooks)
    ]
    return [codes[i * n_codebooks : (i + 1) * n_codebooks] for i in range(n_frames)]
