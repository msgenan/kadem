import random

import pytest

from kadem.codecs.bitpack import (
    CODE_BITS,
    FRAMES_PER_PAYLOAD,
    NUM_CODEBOOKS,
    pack_codes,
    payload_size,
    unpack_codes,
)


def random_frames(n_frames: int, n_codebooks: int = NUM_CODEBOOKS, bits: int = CODE_BITS):
    rng = random.Random(n_frames * 31 + n_codebooks)
    return [[rng.randrange(1 << bits) for _ in range(n_codebooks)] for _ in range(n_frames)]


@pytest.mark.parametrize("n_frames", [1, 2, 3, FRAMES_PER_PAYLOAD, 7, 255])
def test_round_trip_11_bits_8_codebooks(n_frames: int) -> None:
    frames = random_frames(n_frames)
    payload = pack_codes(frames)
    assert payload[0] == n_frames
    assert unpack_codes(payload) == frames


def test_default_payload_is_45_bytes_and_about_1_1_kbps() -> None:
    payload = pack_codes(random_frames(FRAMES_PER_PAYLOAD))
    assert len(payload) == payload_size(FRAMES_PER_PAYLOAD) == 1 + 44
    kbps = len(payload) * 8 / (FRAMES_PER_PAYLOAD * 80)  # bits per ms = kbps
    assert kbps == pytest.approx(1.125)


def test_extreme_codes_survive() -> None:
    frames = [
        [0] * NUM_CODEBOOKS,
        [(1 << CODE_BITS) - 1] * NUM_CODEBOOKS,
        [1, 2, 4, 8, 16, 1024, 2047, 0],
    ]
    assert unpack_codes(pack_codes(frames)) == frames


def test_bit_order_is_msb_first_frame_major() -> None:
    frames = [[2047, 0, 0, 0, 0, 0, 0, 0]]
    payload = pack_codes(frames)
    assert payload[1:3] == bytes([0xFF, 0xE0])
    assert payload[3:] == bytes(len(payload) - 3)


def test_non_byte_aligned_sizes_are_padded() -> None:
    frames = random_frames(3, n_codebooks=3, bits=5)  # 45 bits -> 6 bytes
    payload = pack_codes(frames, n_codebooks=3, bits=5)
    assert len(payload) == 1 + 6
    assert unpack_codes(payload, n_codebooks=3, bits=5) == frames


def test_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        pack_codes([])
    with pytest.raises(ValueError):
        pack_codes([[0] * (NUM_CODEBOOKS - 1)])
    with pytest.raises(ValueError):
        pack_codes([[1 << CODE_BITS] + [0] * (NUM_CODEBOOKS - 1)])
    with pytest.raises(ValueError):
        unpack_codes(b"")
    with pytest.raises(ValueError):
        unpack_codes(pack_codes(random_frames(2))[:-1])


def test_rejects_zero_frame_header() -> None:
    with pytest.raises(ValueError):
        unpack_codes(b"\x00")


def test_rejects_padded_or_truncated_payload() -> None:
    payload = pack_codes(random_frames(FRAMES_PER_PAYLOAD))
    with pytest.raises(ValueError):
        unpack_codes(payload + b"\x00")
    with pytest.raises(ValueError):
        unpack_codes(bytes([FRAMES_PER_PAYLOAD + 1]) + payload[1:])
