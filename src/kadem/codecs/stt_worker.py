"""Whisper in its own process, so a transcription never holds the call process's GIL.

`ProcessBackend` is a `stt.Backend` whose `transcribe` sends the 16 kHz audio over a pipe to a
worker process (start method "spawn", the same on macOS and Windows) and waits for the words.
The worker builds the real backend once, at start, and keeps it for every utterance. Trimming,
the hallucination filter and prosody stay in the caller's process; only Whisper moves.

A worker that dies, hangs past `TIMEOUT_S` or fails to load its model is logged with its exit
code and the request raises `SttWorkerError`; the next utterance starts a fresh worker.
Off by default: Whisper stays in the call process unless `KADEM_STT_PROCESS=1`.
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import os
import signal
import threading
import traceback
from collections.abc import Callable
from multiprocessing import get_context
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess

import numpy as np

from kadem.codecs.stt import Backend, Word, default_backend

log = logging.getLogger("kadem.codecs.stt_worker")

ENV = "KADEM_STT_PROCESS"
TIMEOUT_S = 120.0  # the first request also loads the model; a turbo utterance takes seconds
STOP_S = 3.0  # on close, wait this long for the worker to leave before terminating it

Factory = Callable[[], Backend]


class SttWorkerError(RuntimeError):
    """The worker process died, hung, or could not transcribe."""


def enabled() -> bool:
    return os.environ.get(ENV, "0").strip().lower() in ("1", "true", "yes", "on")


def _serve(conn: Connection, factory: Factory) -> None:
    """Worker process: build the backend once, then answer one request per message."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C reaches the parent, which closes us
    try:
        backend = factory()
    except Exception:
        conn.send(("error", "model load failed:\n" + traceback.format_exc()))
        return
    while True:
        try:
            audio = conn.recv()
        except EOFError:  # the parent is gone
            return
        if audio is None:  # orderly stop
            return
        try:
            conn.send(("ok", backend.transcribe(audio)))
        except Exception:
            conn.send(("error", traceback.format_exc()))


class _Worker:
    def __init__(self, factory: Factory) -> None:
        ctx = get_context("spawn")
        self.conn, child = ctx.Pipe()
        # Daemon: never outlives the call process, even if close() is not reached.
        self.proc: BaseProcess = ctx.Process(
            target=_serve, args=(child, factory), name="kadem-stt", daemon=True
        )
        self.proc.start()
        child.close()
        log.info("Whisper worker started (pid %s)", self.proc.pid)

    def stop(self, timeout: float = STOP_S) -> None:
        if self.proc.is_alive():
            with contextlib.suppress(OSError):  # already gone; join below tells
                self.conn.send(None)
            self.proc.join(timeout)
            if self.proc.is_alive():
                log.error("Whisper worker (pid %s) did not stop, terminating", self.proc.pid)
                self.proc.terminate()
                self.proc.join(timeout)
        self.conn.close()


class ProcessBackend:
    """`stt.Backend` that runs `factory()`'s backend in one worker process; thread-safe."""

    def __init__(self, factory: Factory = default_backend, timeout: float = TIMEOUT_S) -> None:
        self._factory = factory
        self._timeout = timeout
        self._worker: _Worker | None = None
        self._lock = threading.Lock()  # one request on the pipe at a time
        self._closed = False

    @property
    def pid(self) -> int | None:
        return None if self._worker is None else self._worker.proc.pid

    def transcribe(self, audio16k: np.ndarray) -> tuple[str, list[Word]]:
        with self._lock:
            if self._closed:
                raise SttWorkerError("the Whisper worker is closed")
            worker = self._live_worker()
            try:
                worker.conn.send(np.ascontiguousarray(audio16k, dtype=np.float32))
                if not worker.conn.poll(self._timeout):
                    self._drop(f"gave no answer in {self._timeout:.0f} s")
                    raise SttWorkerError("the Whisper worker timed out")
                status, result = worker.conn.recv()
            except (EOFError, OSError) as exc:
                last = _pending_error(worker.conn)  # e.g. the model load traceback
                self._drop("died")
                raise SttWorkerError(f"the Whisper worker died{last}") from exc
            if status != "ok":
                if not worker.proc.is_alive() or str(result).startswith("model load failed"):
                    self._drop("could not load the model")
                raise SttWorkerError(f"Whisper failed in the worker:\n{result}")
            return result

    def close(self) -> None:
        """Stop the worker; later requests raise. Safe to call twice."""
        with self._lock:
            self._closed = True
            worker, self._worker = self._worker, None
        if worker is not None:
            worker.stop()

    def _live_worker(self) -> _Worker:
        if self._worker is not None and not self._worker.proc.is_alive():
            self._drop("exited")
        if self._worker is None:
            self._worker = _Worker(self._factory)
        return self._worker

    def _drop(self, what: str) -> None:
        """Log why the worker is lost and end it; the next request starts a new one."""
        worker, self._worker = self._worker, None
        if worker is None:
            return
        worker.proc.join(0.2)
        log.error(
            "Whisper worker (pid %s) %s, exit code %s; a new one starts with the next utterance",
            worker.proc.pid,
            what,
            worker.proc.exitcode,
        )
        if worker.proc.is_alive():
            worker.proc.terminate()
            worker.proc.join(STOP_S)
        worker.conn.close()


def _pending_error(conn: Connection) -> str:
    """The worker's last message if it left one before dying, else ""."""
    try:
        if conn.poll(0):
            status, result = conn.recv()
            if status != "ok":
                return f":\n{result}"
    except (EOFError, OSError, ValueError):
        pass  # nothing readable; the exit code is logged by _drop
    return ""


_shared: ProcessBackend | None = None
_shared_lock = threading.Lock()


def shared_backend() -> ProcessBackend:
    """One worker (one Whisper in memory) for every `Transcriber` of this process."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = ProcessBackend()
            atexit.register(_shared.close)
        return _shared
