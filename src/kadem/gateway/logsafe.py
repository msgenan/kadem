"""Content-free logging for the gateway (issue #82, G11; contract 8.3).

A gateway log line never holds a phone number, transcript text or audio. Instead of the content it
logs a description of it:

- `mask_number`: the last two digits only (`**53`), the masked id of contract 8.3.
- `number_tag`: a short keyed digest of a number, so one caller can be followed across log lines
  without the number; without the key it cannot be reversed by trying all numbers.
- `describe_text` / `describe_audio`: length only (`42 chars`, `1.28 s`).
- `NumberFilter`: a safety net on a logger that masks any phone-number-like digit run left in a
  record (seven or more digits, spaces, dashes or a leading `+` allowed between them).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re

_NUMBER = re.compile(r"\+?\d(?:[\s-]?\d){6,}")


def mask_number(number: str) -> str:
    """The masked id of a phone number: its last two digits (`+90 532 111 22 53` -> `**53`)."""
    digits = "".join(c for c in number if c.isdigit())
    return "**" + digits[-2:] if len(digits) > 2 else "**"


def number_tag(number: str, key: bytes) -> str:
    """An 8-hex-character keyed digest of a number's digits: same number, same tag."""
    digits = "".join(c for c in number if c.isdigit())
    return hmac.new(key, b"kadem-number|" + digits.encode(), hashlib.sha256).hexdigest()[:8]


def describe_text(text: str) -> str:
    """A transcript's length, never its words."""
    return f"{len(text)} chars"


def describe_audio(pcm: bytes, rate: int = 8000, sample_bytes: int = 2) -> str:
    """A PCM buffer's duration, never its samples (default: 8 kHz s16le, contract 2)."""
    return f"{len(pcm) / (rate * sample_bytes):.2f} s"


class NumberFilter(logging.Filter):
    """Masks phone-number-like digit runs in every record that passes through it."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        masked = _NUMBER.sub(lambda m: mask_number(m.group()), message)
        if masked != message:
            record.msg, record.args = masked, None
        return True
