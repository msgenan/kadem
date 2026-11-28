"""Seal for gateway frame payloads on the narrow link: ChaCha20-Poly1305 (issue #82, G11).

The relay between two gateways forwards frames it cannot read. Each frame's payload (Opus, Mimi
or AnlamPacket bytes) is sealed by the sending gateway and opened by the receiving one:

- **Key per pair.** Both gateways hold the same 32-byte master key in `KADEM_GATEWAY_KEY`
  (64 hex characters, for example from `python -c "import secrets; print(secrets.token_hex(32))"`).
  It never goes in the repo or a log. Each pair gets its own key, derived with HKDF-SHA256 from
  the master key and the pair id, so the two legs of a pair share it and other pairs do not.
- **Nonce from `dir` and `seq`, never sent.** 12 bytes: one direction byte (`a-b` = 1,
  `b-a` = 2), three zero bytes, `seq` as u64 big-endian. Within a pair a (dir, seq) is used
  once, so a nonce never repeats under one key as long as a pair id is not reused with the same
  master key (pair ids carry the time; rotate the key per event).
- **Header bound.** The frame's `call_id`, `tier` and `kind` are authenticated (not encrypted):
  a frame moved to another leg, tier or kind fails to open.
- **Overhead.** A sealed payload is the plaintext length plus the 16-byte Poly1305 tag.

`LegSeal` is one leg's seal; the sender leg seals with it and the receiver leg opens with a
`LegSeal` for the same `call_id` (both take the master key as `seal_key`). The gateway process
reads the key once at start with `startup_key`.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

KEY_ENV = "KADEM_GATEWAY_KEY"
KEY_BYTES = 32
TAG_BYTES = 16  # added to every sealed payload
DIRECTIONS = {"a-b": 1, "b-a": 2}
_MAX_SEQ = 2**64 - 1
_KDF_INFO = b"kadem-gateway-seal-v1|"

log = logging.getLogger(__name__)


class SealError(Exception):
    """A sealed payload did not open: wrong key, wrong header, wrong seq or tampered bytes."""


def master_key_from_env(env: Mapping[str, str] | None = None) -> bytes | None:
    """The master key from `KADEM_GATEWAY_KEY`, or `None` when it is not set (sealing off).

    A malformed value raises `ValueError`; the message never contains the value.
    """
    raw = (os.environ if env is None else env).get(KEY_ENV, "").strip()
    if not raw:
        return None
    try:
        key = bytes.fromhex(raw)
    except ValueError:
        raise ValueError(f"{KEY_ENV} must be {KEY_BYTES * 2} hex characters") from None
    if len(key) != KEY_BYTES:
        raise ValueError(f"{KEY_ENV} must be {KEY_BYTES * 2} hex characters")
    return key


def startup_key(env: Mapping[str, str] | None = None) -> bytes | None:
    """The master key for a gateway process at start; when unset, one warning and no sealing."""
    key = master_key_from_env(env)
    if key is None:
        log.warning("%s is not set: frames cross the relay unsealed", KEY_ENV)
    return key


def pair_key(master: bytes, pair_id: str) -> bytes:
    """The pair's own 32-byte key, derived from the master key and the pair id."""
    if len(master) != KEY_BYTES:
        raise ValueError(f"master key must be {KEY_BYTES} bytes")
    if not pair_id:
        raise ValueError("pair id is empty")
    hkdf = HKDF(
        algorithm=hashes.SHA256(), length=KEY_BYTES, salt=None, info=_KDF_INFO + pair_id.encode()
    )
    return hkdf.derive(master)


def nonce(direction: str, seq: int) -> bytes:
    """The 12-byte nonce of frame `seq` in `direction`; both gateways compute it, it is not sent."""
    if direction not in DIRECTIONS:
        raise ValueError(f"unknown direction {direction!r}")
    if not 0 <= seq <= _MAX_SEQ:
        raise ValueError("seq out of range")
    return bytes([DIRECTIONS[direction], 0, 0, 0]) + seq.to_bytes(8, "big")


def split_call_id(call_id: str) -> tuple[str, str]:
    """`<pair>-<dir>` -> (pair, dir), for example `a-153402-a-b` -> (`a-153402`, `a-b`)."""
    for direction in DIRECTIONS:
        suffix = "-" + direction
        if call_id.endswith(suffix) and len(call_id) > len(suffix):
            return call_id[: -len(suffix)], direction
    raise ValueError("call id is not <pair>-<dir>")


class LegSeal:
    """Seals and opens the frame payloads of one leg (`call_id` = `<pair>-<dir>`)."""

    def __init__(self, master: bytes, call_id: str) -> None:
        pair, self.direction = split_call_id(call_id)
        self.call_id = call_id
        self._aead = ChaCha20Poly1305(pair_key(master, pair))
        self._last_sealed = -1

    def _header(self, tier: int, kind: str) -> bytes:
        return f"{self.call_id}|{tier}|{kind}".encode()

    def seal(self, seq: int, payload: bytes, *, tier: int, kind: str) -> bytes:
        """Seal frame `seq`'s payload. Each `seq` is sealed once and in increasing order."""
        if seq <= self._last_sealed:
            raise ValueError("seq must increase: a nonce is never reused")
        sealed = self._aead.encrypt(nonce(self.direction, seq), payload, self._header(tier, kind))
        self._last_sealed = seq
        return sealed

    def open(self, seq: int, sealed: bytes, *, tier: int, kind: str) -> bytes:
        """Open frame `seq`'s sealed payload or raise `SealError`."""
        try:
            return self._aead.decrypt(nonce(self.direction, seq), sealed, self._header(tier, kind))
        except (InvalidTag, ValueError):
            raise SealError(f"{self.call_id}: frame {seq} did not open") from None
