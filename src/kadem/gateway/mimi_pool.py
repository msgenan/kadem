"""One Mimi model per tier-2 stream, so concurrent calls do not share streaming state (#81).

Mimi keeps its causal streaming state inside the model object (`load_mimi` turns streaming on for
batch size 1). Two `MimiEncoder`s, or two `MimiDecoder`s, built on the same model would push
frames of different calls through the same convolution and transformer buffers and corrupt both.
The gateway runs one encoder and one decoder per call, so it takes every stream's model from a
`MimiPool`: a stream gets a model nobody else is using, freshly reset, and gives it back at the
end. When all models are taken `acquire` returns None and the caller falls back to tier 3.

Models are loaded lazily, at most `size` of them; loading takes seconds and the first one pulls
in torch, so call `acquire` off the event loop. The pool itself has no torch import and is
tested in CI with fake models.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from kadem.codecs.bitpack import NUM_CODEBOOKS

DEFAULT_STREAMS = 2  # one encoder + one decoder: a single call on the team server


def _load_mimi(codebooks: int = NUM_CODEBOOKS) -> Any:
    """A model computing `codebooks` codes per frame: 8, or 16 for tier 2's wide step (#174)."""
    from kadem.codecs.neural import load_mimi

    return load_mimi(num_codebooks=codebooks)


class MimiPool:
    """Hands out at most `size` Mimi models, each to one stream at a time."""

    def __init__(
        self,
        size: int = DEFAULT_STREAMS,
        load: Callable[[], Any] | None = None,
        *,
        codebooks: int = NUM_CODEBOOKS,
    ) -> None:
        if size < 1:
            raise ValueError(f"pool size must be at least 1, got {size}")
        self._size = size
        self._load = load or (lambda: _load_mimi(codebooks))
        self._lock = threading.Lock()
        self._idle: list[Any] = []
        self._busy: list[Any] = []  # compared by identity, models need not be hashable
        self._reserved = 0  # models loaded or being loaded

    @property
    def size(self) -> int:
        return self._size

    @property
    def in_use(self) -> int:
        with self._lock:
            return len(self._busy)

    def acquire(self) -> Any | None:
        """A model for one new stream with its streaming state reset; None when all are taken.

        Loads a model on first need (slow, blocking); a failed load frees its slot and raises.
        """
        with self._lock:
            if self._idle:
                model = self._idle.pop()
            elif self._reserved < self._size:
                self._reserved += 1
                model = None
            else:
                return None
        if model is None:
            try:
                model = self._load()
            except BaseException:
                with self._lock:
                    self._reserved -= 1
                raise
        try:
            model.reset_streaming()  # drop whatever the previous stream left in the buffers
        except BaseException:
            with self._lock:
                self._idle.append(model)
            raise
        with self._lock:
            self._busy.append(model)
        return model

    def release(self, model: Any) -> None:
        """Give back a model from `acquire`; the stream must not use it afterwards."""
        with self._lock:
            for i, busy in enumerate(self._busy):
                if busy is model:
                    del self._busy[i]
                    self._idle.append(model)
                    return
        raise ValueError("model is not in use from this pool")
