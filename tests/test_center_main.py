"""The center listens on loopback unless `KADEM_CENTER_HOST` opens it on purpose."""

import pytest

from kadem.center.__main__ import center_host


def test_default_host_is_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KADEM_CENTER_HOST", raising=False)
    assert center_host() == "127.0.0.1"


def test_empty_host_is_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KADEM_CENTER_HOST", "")
    assert center_host() == "127.0.0.1"


def test_explicit_host_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KADEM_CENTER_HOST", "0.0.0.0")
    assert center_host() == "0.0.0.0"
