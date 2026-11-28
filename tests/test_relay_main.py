"""The relay listens on loopback unless `KADEM_RELAY_HOST` opens it on purpose."""

import pytest

from kadem.relay.__main__ import relay_host


def test_default_host_is_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KADEM_RELAY_HOST", raising=False)
    assert relay_host() == "127.0.0.1"


def test_empty_host_is_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KADEM_RELAY_HOST", "")
    assert relay_host() == "127.0.0.1"


def test_explicit_host_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KADEM_RELAY_HOST", "0.0.0.0")
    assert relay_host() == "0.0.0.0"
