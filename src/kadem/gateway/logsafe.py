"""Content-free logging for the gateway (issue #82, G11; contract 8.3).

A gateway log line never holds a phone number, transcript text or audio. Instead of the content it
logs a description of it:

- `mask_number`: the last two digits only (`**53`), the masked id of contract 8.3.
- `number_tag`: a short keyed digest of a number, so one caller can be followed across log lines
  without the number; without the key it cannot be reversed by trying all numbers.
- `describe_text` / `describe_audio`: length only (`42 chars`, `1.28 s`).
- `NumberFilter`: a safety net that masks any phone-number-like digit run left in a record or its
  traceback (seven or more digits, spaces, dashes or a leading `+` allowed between them). The
  `-<HHMMSS>-<8 hex>` part of a pair id (#117) is skipped, so `a-153402-7f3c9a1e` stays readable.
  Attach it to a handler (`install`): a filter on a logger does not run for records of its child
  loggers.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re

# A pair id's `-<HHMMSS>-<8 hex>` (group 1, kept as is) or a phone-number-like digit run (masked).
_NUMBER = re.compile(r"(-\d{6}-[0-9a-f]{8})(?![0-9a-f])|\+?\d(?:[\s-]?\d){6,}")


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
        try:
            message = record.getMessage()
        except Exception:  # a bad format string: leave it to the handler's handleError
            return True
        masked = _mask_all(message)
        if masked != message:
            record.msg, record.args = masked, None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = _mask_all(record.exc_text)
        return True


def install(logger: logging.Logger | None = None) -> None:
    """Attach one `NumberFilter` to every handler of `logger` (default: the root logger).

    Call it after the handlers exist (after `logging.basicConfig`); calling it twice is harmless.
    """
    for handler in (logger or logging.getLogger()).handlers:
        if not any(isinstance(f, NumberFilter) for f in handler.filters):
            handler.addFilter(NumberFilter())


def mask_text(text: str) -> str:
    """`text` with every phone-number-like digit run masked, as `NumberFilter` does for logs."""
    return _mask_all(text)


def _mask_all(text: str) -> str:
    return _NUMBER.sub(lambda m: m.group(1) or mask_number(m.group()), text)
