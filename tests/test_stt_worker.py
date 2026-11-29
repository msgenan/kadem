"""Whisper worker process (`codecs.stt_worker`) with a fake model: no Whisper is loaded.

The fakes are module-level so the spawned worker can unpickle them. Audio length picks the
fake's behaviour: 1 sample raises, 2 kills the worker, 3 hangs.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterator

import numpy as np
import pytest

from kadem.codecs import stt, stt_worker
from kadem.codecs.stt import Transcriber, Word
from kadem.codecs.stt_worker import ProcessBackend, SttWorkerError
from kadem.edge.meaning import TextChannel

LOADS = 0  # per process: how often the fake model was built there


class FakeWhisper:
    def __init__(self) -> None:
        global LOADS
        LOADS += 1

    def transcribe(self, audio16k: np.ndarray) -> tuple[str, list[Word]]:
        if audio16k.size == 1:
            raise ValueError("bad audio")
        if audio16k.size == 2:
            os._exit(3)
        if audio16k.size == 3:
            time.sleep(30)
        return f"{os.getpid()} {LOADS} {audio16k.size}", [Word("merhaba", 0.0, 0.5)]


def fake_whisper() -> FakeWhisper:
    return FakeWhisper()


def broken_model() -> FakeWhisper:
    raise RuntimeError("no weights")


def answer(backend: ProcessBackend, n: int) -> tuple[int, int, int]:
    text, _ = backend.transcribe(np.zeros(n, dtype=np.float32))
    pid, loads, size = (int(x) for x in text.split())
    return pid, loads, size


@pytest.fixture
def backend() -> Iterator[ProcessBackend]:
    b = ProcessBackend(fake_whisper, timeout=10.0)
    yield b
    b.close()


def test_worker_runs_the_model_in_another_process_and_loads_it_once(
    backend: ProcessBackend,
) -> None:
    text, words = backend.transcribe(np.zeros(160, dtype=np.float32))
    assert words == [Word("merhaba", 0.0, 0.5)]
    pid, loads, size = (int(x) for x in text.split())
    assert pid != os.getpid() and pid == backend.pid
    assert (loads, size) == (1, 160)
    assert answer(backend, 320) == (pid, 1, 320)  # same worker, model not rebuilt


def test_model_error_is_raised_and_the_worker_stays(backend: ProcessBackend) -> None:
    pid, _, _ = answer(backend, 10)
    with pytest.raises(SttWorkerError, match="bad audio"):
        answer(backend, 1)
    assert answer(backend, 10)[0] == pid


def test_dead_worker_is_logged_and_replaced(
    backend: ProcessBackend, caplog: pytest.LogCaptureFixture
) -> None:
    pid, _, _ = answer(backend, 10)
    with (
        caplog.at_level(logging.ERROR, "kadem.codecs.stt_worker"),
        pytest.raises(SttWorkerError, match="died"),
    ):
        answer(backend, 2)
    assert "exit code 3" in caplog.text
    new_pid, loads, _ = answer(backend, 10)
    assert new_pid != pid and loads == 1


def test_hung_worker_times_out_and_is_replaced(caplog: pytest.LogCaptureFixture) -> None:
    backend = ProcessBackend(fake_whisper, timeout=3.0)
    try:
        pid, _, _ = answer(backend, 10)
        with (
            caplog.at_level(logging.ERROR, "kadem.codecs.stt_worker"),
            pytest.raises(SttWorkerError, match="timed out"),
        ):
            answer(backend, 3)
        assert "gave no answer" in caplog.text
        assert answer(backend, 10)[0] != pid
    finally:
        backend.close()


def test_model_load_failure_is_reported_not_swallowed(caplog: pytest.LogCaptureFixture) -> None:
    backend = ProcessBackend(broken_model, timeout=10.0)
    try:
        with (
            caplog.at_level(logging.ERROR, "kadem.codecs.stt_worker"),
            pytest.raises(SttWorkerError, match="no weights"),
        ):
            answer(backend, 10)
        assert "Whisper worker" in caplog.text
        with pytest.raises(SttWorkerError, match="no weights"):  # tried again, not stuck
            answer(backend, 10)
    finally:
        backend.close()


def test_close_stops_the_worker_and_later_requests_fail() -> None:
    backend = ProcessBackend(fake_whisper, timeout=10.0)
    answer(backend, 10)
    worker = backend._worker  # pyright: ignore[reportPrivateUsage]
    assert worker is not None
    backend.close()
    backend.close()
    assert not worker.proc.is_alive() and worker.proc.exitcode == 0
    with pytest.raises(SttWorkerError, match="closed"):
        answer(backend, 10)


async def test_text_channel_gets_utterances_through_the_worker(backend: ProcessBackend) -> None:
    from kadem.codecs.anlam import Location

    sr = 24_000
    t = np.arange(sr) / sr
    voice = (0.3 * np.sin(2 * np.pi * 220 * t) * 32767).astype(np.int16)
    pcm = np.concatenate([np.zeros(sr // 2, np.int16), voice, np.zeros(sr // 2, np.int16)])
    channel = TextChannel(Transcriber(backend))
    utt = await channel.utterance(pcm.tobytes(), Location(lat_e5=1, lon_e5=1))
    assert utt is not None and utt.text.split()[0] == str(backend.pid)
    assert utt.payload


def test_transcriber_uses_the_shared_worker_only_when_turned_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = FakeWhisper()
    monkeypatch.setattr(stt, "default_backend", lambda: local)
    monkeypatch.delenv(stt_worker.ENV, raising=False)
    assert Transcriber().backend is local  # off by default
    monkeypatch.setenv(stt_worker.ENV, "0")
    assert Transcriber().backend is local
    monkeypatch.setenv(stt_worker.ENV, "1")
    shared = Transcriber().backend
    assert shared is stt_worker.shared_backend() and isinstance(shared, ProcessBackend)
    assert shared.pid is None  # nothing spawned until the first utterance
