"""Binary frame layout (contract 4.3, #105): encode/decode, truncated fields, JSON rebuild."""

import base64
import json

import pytest

from kadem.edge import relay_client as rc
from kadem.gateway import frames

T_MS = 1_764_331_200_123  # a real 13-digit epoch ms


def test_round_trip_and_header_size() -> None:
    payload = bytes(range(45))
    data = frames.encode(7, 17, 2, "audio", T_MS, payload)
    assert len(data) == frames.HEADER_BYTES + len(payload) == 9 + 45
    assert data[0] == frames.VERSION and data[1] == 7
    got = frames.decode(data)
    assert (got.leg, got.seq, got.tier, got.kind, got.payload) == (7, 17, 2, "audio", payload)
    assert got.t_send_ms == T_MS & 0xFFFFFFFF
    for kind in frames.KINDS:
        for tier in frames.TIERS:
            back = frames.decode(frames.encode(255, 65535, tier, kind, 0, b""))
            assert (back.tier, back.kind, back.leg, back.seq) == (tier, kind, 255, 65535)


def test_seq_and_time_are_truncated() -> None:
    got = frames.decode(frames.encode(1, 65536 + 3, 1, "utterance", T_MS, b"x"))
    assert got.seq == 3


@pytest.mark.parametrize(
    "data",
    [
        b"",
        bytes(8),  # shorter than the header
        bytes([2, 1, 0, 1, 0x01, 0, 0, 0, 0]),  # another version
        bytes([1, 0, 0, 1, 0x01, 0, 0, 0, 0]),  # leg 0
        bytes([1, 1, 0, 1, 0x04, 0, 0, 0, 0]),  # tier 4
        bytes([1, 1, 0, 1, 0x31, 0, 0, 0, 0]),  # kind 3
    ],
)
def test_bad_frames_are_refused(data: bytes) -> None:
    with pytest.raises(ValueError):
        frames.decode(data)


def test_bad_fields_are_refused_on_encode() -> None:
    with pytest.raises(ValueError):
        frames.encode(0, 1, 1, "audio", 0, b"")
    with pytest.raises(ValueError):
        frames.encode(256, 1, 1, "audio", 0, b"")
    with pytest.raises(ValueError):
        frames.encode(1, 1, 4, "audio", 0, b"")
    with pytest.raises(ValueError):
        frames.encode(1, 1, 1, "noise", 0, b"")


def test_nearest_restores_across_a_wrap() -> None:
    assert frames.nearest(65535, 0, 16) == 65536
    assert frames.nearest(65536, 65535, 16) == 65535  # a late frame from before the wrap
    assert frames.nearest(10, 12, 16) == 12
    assert frames.nearest(131072 + 5, 3, 16) == 131072 + 3
    assert frames.nearest(T_MS, T_MS & 0xFFFFFFFF, 32) == T_MS
    assert frames.nearest(T_MS + 5_000, (T_MS - 2_000) & 0xFFFFFFFF, 32) == T_MS - 2_000
    wrap = (T_MS | 0xFFFFFFFF) + 1  # the next multiple of 2^32
    assert frames.nearest(wrap + 10, (wrap - 30) & 0xFFFFFFFF, 32) == wrap - 30


def test_restore_seq() -> None:
    assert frames.restore_seq(None, 1) == 1
    assert frames.restore_seq(65535, 0) == 65536
    assert frames.restore_seq(70000, 70001 & 0xFFFF) == 70001


def test_to_message_matches_the_json_frame() -> None:
    payload = b"\x04" + bytes(44)
    got = frames.decode(frames.encode(3, 70001, 2, "audio", T_MS, payload))
    msg = frames.to_message(got, "a-1-a-b", 70001, T_MS)
    assert msg == rc.frame("a-1-a-b", 70001, 2, "audio", payload, T_MS)
    assert base64.b64decode(msg["payload_b64"]) == payload


def test_binary_is_much_smaller_than_json_for_tier_1() -> None:
    payload = bytes(46)  # a typical tier-1 frame: 3 Opus packets with their length bytes
    as_json = len(json.dumps(rc.frame("a-153402-a-b", 1234, 1, "audio", payload, T_MS)).encode())
    as_binary = len(frames.encode(1, 1234, 1, "audio", T_MS, payload))
    assert as_binary == 55 and as_json > 3 * as_binary
