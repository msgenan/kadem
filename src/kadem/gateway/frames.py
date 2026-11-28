"""Binary frame (contract 4.3, v2 #105): a relay `frame` as one binary WebSocket message.

9 bytes of header, big-endian, then the raw payload: `version` (u8), `leg` (u8, the call's short
id from `call_accepted` / `call_incoming`), `seq` (u16, low 16 bits), `tier` | `kind` << 4 (u8),
`t_send_ms` (u32, low 32 bits). Truncated fields are restored with `nearest`. The relay, the
gateway sender and the gateway receiver all use this module; nobody re-implements the layout.
"""

from __future__ import annotations

import base64
import struct
from dataclasses import dataclass
from typing import Any

VERSION = 1
HEADER = struct.Struct(">BBHBI")
HEADER_BYTES = HEADER.size  # 9
KINDS = ("audio", "intro", "utterance")  # index = the kind nibble
TIERS = (1, 2, 3)
LEG_MIN, LEG_MAX = 1, 255
SEQ_BITS, TIME_BITS = 16, 32


@dataclass(frozen=True)
class BinFrame:
    leg: int
    seq: int  # low 16 bits as sent; `nearest` restores the full value
    tier: int
    kind: str
    t_send_ms: int  # low 32 bits as sent
    payload: bytes


def encode(leg: int, seq: int, tier: int, kind: str, t_send_ms: int, payload: bytes) -> bytes:
    """One binary frame; `seq` and `t_send_ms` are the full values (truncated here)."""
    if not LEG_MIN <= leg <= LEG_MAX:
        raise ValueError(f"leg {leg} out of range")
    if tier not in TIERS:
        raise ValueError(f"tier {tier} out of range")
    flags = tier | KINDS.index(kind) << 4  # ValueError for an unknown kind
    head = HEADER.pack(VERSION, leg, seq & 0xFFFF, flags, t_send_ms & 0xFFFFFFFF)
    return head + payload


def decode(data: bytes) -> BinFrame:
    """Parse one binary frame; ValueError for a short message, another version or bad bits."""
    if len(data) < HEADER_BYTES:
        raise ValueError(f"binary frame of {len(data)} bytes is shorter than its header")
    version, leg, seq, flags, t_ms = HEADER.unpack_from(data)
    if version != VERSION:
        raise ValueError(f"binary frame version {version}")
    tier, kind = flags & 0x0F, flags >> 4
    if tier not in TIERS or kind >= len(KINDS) or leg < LEG_MIN:
        raise ValueError(f"binary frame with leg {leg}, tier {tier}, kind {kind}")
    return BinFrame(leg, seq, tier, KINDS[kind], t_ms, bytes(data[HEADER_BYTES:]))


def nearest(reference: int, low: int, bits: int) -> int:
    """The integer closest to `reference` whose low `bits` bits are `low`."""
    span = 1 << bits
    value = (reference & ~(span - 1)) | (low & (span - 1))
    if value - reference > span // 2:
        value -= span
    elif reference - value > span // 2:
        value += span
    return value


def restore_seq(top: int | None, low: int) -> int:
    """The full `seq` of a frame from its low 16 bits; `top` is the highest seen so far."""
    return low if top is None else nearest(top, low, SEQ_BITS)


def to_message(frame: BinFrame, call_id: str, seq: int, t_send_ms: int) -> dict[str, Any]:
    """The JSON `frame` message for a binary frame, with `seq` and `t_send_ms` restored."""
    return {
        "type": "frame",
        "call_id": call_id,
        "seq": seq,
        "tier": frame.tier,
        "kind": frame.kind,
        "t_send_ms": t_send_ms,
        "payload_b64": base64.b64encode(frame.payload).decode("ascii"),
    }
