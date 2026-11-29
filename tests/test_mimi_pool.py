"""Mimi model pool (#81): every tier-2 stream gets its own model, so streams cannot corrupt each
other. Pure logic with fake stateful models; the real Mimi check is in `test_mimi_streams.py`."""

from __future__ import annotations

import threading

import pytest

from kadem.gateway import mimi_pool
from kadem.gateway.mimi_pool import MimiPool


class FakeMimi:
    """Stand-in for a streaming model: the output depends on everything fed since the last reset."""

    def __init__(self) -> None:
        self.state = 0
        self.resets = 0

    def reset_streaming(self) -> None:
        self.state = 0
        self.resets += 1

    def step(self, x: int) -> int:
        self.state = self.state * 3 + x
        return self.state


class Loader:
    def __init__(self) -> None:
        self.loaded: list[FakeMimi] = []

    def __call__(self) -> FakeMimi:
        model = FakeMimi()
        self.loaded.append(model)
        return model


def _run(model: FakeMimi, xs: list[int]) -> list[int]:
    return [model.step(x) for x in xs]


A = [1, 2, 3, 4, 5]
B = [7, 0, 9, 1, 2]


def test_two_concurrent_streams_match_running_alone() -> None:
    solo_a = _run(FakeMimi(), A)
    solo_b = _run(FakeMimi(), B)

    pool = MimiPool(2, load=Loader())
    ma, mb = pool.acquire(), pool.acquire()
    assert ma is not None and mb is not None
    out_a: list[int] = []
    out_b: list[int] = []
    for xa, xb in zip(A, B, strict=True):  # frames of the two calls interleave
        out_a.append(ma.step(xa))
        out_b.append(mb.step(xb))

    assert out_a == solo_a
    assert out_b == solo_b


def test_shared_model_corrupts_streams() -> None:
    """The bug the pool exists for: one model, two interleaved streams."""
    shared = FakeMimi()
    out_a: list[int] = []
    for xa, xb in zip(A, B, strict=True):
        out_a.append(shared.step(xa))
        shared.step(xb)
    assert out_a != _run(FakeMimi(), A)


def test_streams_get_distinct_models_and_none_when_full() -> None:
    loader = Loader()
    pool = MimiPool(2, load=loader)
    first, second = pool.acquire(), pool.acquire()
    assert first is not None and second is not None and first is not second
    assert pool.acquire() is None
    assert pool.in_use == 2
    assert len(loader.loaded) == 2


def test_models_load_lazily() -> None:
    loader = Loader()
    pool = MimiPool(3, load=loader)
    assert loader.loaded == []
    pool.acquire()
    assert len(loader.loaded) == 1


def test_released_model_is_reused_with_fresh_state() -> None:
    loader = Loader()
    pool = MimiPool(1, load=loader)
    model = pool.acquire()
    assert model is not None
    _run(model, A)
    pool.release(model)
    assert pool.in_use == 0

    again = pool.acquire()
    assert again is model and again is not None
    assert len(loader.loaded) == 1
    assert _run(again, B) == _run(FakeMimi(), B)  # nothing left over from stream A


def test_failed_load_frees_the_slot() -> None:
    calls = 0

    def flaky() -> FakeMimi:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("weights missing")
        return FakeMimi()

    pool = MimiPool(1, load=flaky)
    with pytest.raises(RuntimeError):
        pool.acquire()
    assert pool.in_use == 0
    assert pool.acquire() is not None


def test_failed_reset_returns_the_model_to_the_pool() -> None:
    class BrokenOnce(FakeMimi):
        fail = True

        def reset_streaming(self) -> None:
            if BrokenOnce.fail:
                BrokenOnce.fail = False
                raise RuntimeError("reset failed")
            super().reset_streaming()

    loaded: list[BrokenOnce] = []

    def load() -> BrokenOnce:
        loaded.append(BrokenOnce())
        return loaded[-1]

    pool = MimiPool(1, load=load)
    with pytest.raises(RuntimeError):
        pool.acquire()
    assert pool.in_use == 0
    again = pool.acquire()  # the slot is not lost and the model is not loaded twice
    assert again is loaded[0]
    assert len(loaded) == 1


def test_release_rejects_unknown_or_double_release() -> None:
    pool = MimiPool(1, load=Loader())
    with pytest.raises(ValueError):
        pool.release(FakeMimi())
    model = pool.acquire()
    pool.release(model)
    with pytest.raises(ValueError):
        pool.release(model)


def test_size_must_be_positive() -> None:
    with pytest.raises(ValueError):
        MimiPool(0, load=Loader())


def test_threads_never_share_a_model() -> None:
    loader = Loader()
    pool = MimiPool(3, load=loader)
    got: list[FakeMimi | None] = []
    lock = threading.Lock()
    start = threading.Barrier(8)

    def worker() -> None:
        start.wait()
        model = pool.acquire()
        with lock:
            got.append(model)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    models = [m for m in got if m is not None]
    assert len(models) == 3
    assert len({id(m) for m in models}) == 3
    assert len(loader.loaded) == 3


@pytest.mark.parametrize("codebooks", [None, 16])
def test_the_default_loader_computes_8_codebooks_unless_told(
    monkeypatch: pytest.MonkeyPatch, codebooks: int | None
) -> None:
    # Tier 2's wide step is off by default (#174): the models compute the 8 codes main did.
    asked: list[int] = []

    def load(n: int = 8) -> FakeMimi:
        asked.append(n)
        return FakeMimi()

    monkeypatch.setattr(mimi_pool, "_load_mimi", load)
    pool = MimiPool(1) if codebooks is None else MimiPool(1, codebooks=codebooks)
    assert pool.acquire() is not None
    assert asked == [codebooks or 8]
