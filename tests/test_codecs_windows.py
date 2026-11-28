"""Pure-logic checks for the Windows-specific codec workarounds (no models needed)."""

from __future__ import annotations

import logging
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest

from kadem.codecs import neural, stt, tts


def test_ascii_path_unchanged_for_ascii_path() -> None:
    assert tts._ascii_path("C:/plain/path") == "C:/plain/path"


def test_ascii_path_unchanged_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert tts._ascii_path("/Users/ayşe/espeak-ng-data") == "/Users/ayşe/espeak-ng-data"


def test_espeak_kwargs_empty_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert tts._espeak_kwargs() == {}


@pytest.mark.skipif(sys.platform != "win32", reason="8.3 short names are a Windows feature")
def test_ascii_path_shortens_or_warns_on_windows(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "çöğüş"
    folder.mkdir()
    with caplog.at_level(logging.WARNING, logger=tts.log.name):
        result = tts._ascii_path(folder)
    if result.isascii():
        assert Path(result).samefile(folder)
    else:  # 8.3 names disabled on this volume: path unchanged, reason logged
        assert result == str(folder)
        assert "short name" in caplog.text


def test_ascii_path_warns_when_short_name_missing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Kernel32:
        @staticmethod
        def GetShortPathNameW(*_args: object) -> int:
            return 0

    class Windll:
        kernel32 = Kernel32()

    import ctypes

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", Windll(), raising=False)
    with caplog.at_level(logging.WARNING, logger=tts.log.name):
        assert tts._ascii_path("C:/Kullanıcı/x") == "C:/Kullanıcı/x"
    assert "short name" in caplog.text


def test_stt_windows_without_torch_fails_clearly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "torch", None)  # makes `import torch` raise ImportError
    with pytest.raises(RuntimeError, match="needs torch"):
        stt.FasterWhisperBackend()


def test_needs_eager_only_for_cuda_without_triton(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(neural, "find_spec", lambda _name: None)
    assert neural.needs_eager("cuda")
    assert not neural.needs_eager("cpu")
    assert not neural.needs_eager("mps")
    monkeypatch.setattr(neural, "find_spec", lambda _name: object())
    assert not neural.needs_eager("cuda")


def test_compile_guard_is_noop_when_compiling_works(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(neural, "find_spec", lambda _name: object())
    assert isinstance(neural.compile_guard("cuda"), type(nullcontext()))


def test_compile_guard_disables_moshi_compile_without_triton(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compile_mod = pytest.importorskip("moshi.utils.compile")
    monkeypatch.setattr(neural, "find_spec", lambda _name: None)
    assert not compile_mod._compile_disabled
    with neural.compile_guard("cuda"):
        assert compile_mod._compile_disabled
    assert not compile_mod._compile_disabled


def test_compile_guard_stays_disabled_while_any_thread_is_inside(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compile_mod = pytest.importorskip("moshi.utils.compile")
    monkeypatch.setattr(neural, "find_spec", lambda _name: None)
    first, second = neural.compile_guard("cuda"), neural.compile_guard("cuda")
    with first:
        with second:
            assert compile_mod._compile_disabled
        assert compile_mod._compile_disabled  # inner exit must not re-enable compiling
    assert not compile_mod._compile_disabled
