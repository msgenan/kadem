# pyright: reportMissingImports=false
"""Issue #107: can one machine run 2 or 4 Mimi streams at once in real time?

Each stream takes its own model from the gateway's `MimiPool` and runs in its own thread, the way
the gateway does it. Half the streams encode (20 ms chunks of 24 kHz PCM into `encode_frames`),
half decode (one 320 ms tier-2 payload into `decode_frame`). By default every stream is paced to
the wall clock like a live call; `--no-pace` pushes the audio as fast as possible instead.

Per stream it prints the time per work unit (an encoder call that completes an 80 ms Mimi frame,
or a decoded 320 ms payload) as p50/p95/max, and the real-time factor: compute time divided by
audio time (< 1 keeps up). `late` counts units still running when the next one was due.
Peak RSS of the process is printed after each run.

Usage: uv run python scripts/bench_mimi.py [--streams 2 4] [--seconds 60] [--no-pace]
"""

from __future__ import annotations

import argparse
import statistics
import sys
import threading
import time
from dataclasses import dataclass, field

import numpy as np

from kadem.codecs.bitpack import FRAMES_PER_PAYLOAD, NUM_CODEBOOKS, pack_codes
from kadem.codecs.neural import SAMPLE_RATE, MimiDecoder, MimiEncoder, default_device
from kadem.gateway.mimi_pool import MimiPool

CHUNK_S = 0.020
CHUNK_BYTES = int(SAMPLE_RATE * CHUNK_S) * 2
PAYLOAD_S = 0.080 * FRAMES_PER_PAYLOAD


@dataclass
class Result:
    name: str
    audio_s: float = 0.0
    times: list[float] = field(default_factory=list)  # seconds per work unit
    late: int = 0  # units that finished after the next one was due (paced runs)


def _audio(seconds: float, seed: int) -> bytes:
    """Speech-level noise; Mimi's cost does not depend on what the audio says."""
    rng = np.random.default_rng(seed)
    pcm = rng.normal(0.0, 0.1, int(seconds * SAMPLE_RATE)).clip(-1, 1)
    return (pcm * 32767).astype(np.int16).tobytes()


def _payloads(seconds: float, seed: int) -> list[bytes]:
    rng = np.random.default_rng(seed)
    n = int(seconds / PAYLOAD_S)
    return [
        pack_codes(rng.integers(0, 2048, (FRAMES_PER_PAYLOAD, NUM_CODEBOOKS)).tolist())
        for _ in range(n)
    ]


def _run_encoder(enc: MimiEncoder, pcm: bytes, res: Result, start: float, pace: bool) -> None:
    for i in range(len(pcm) // CHUNK_BYTES):
        due = start + i * CHUNK_S
        if pace and (wait := due - time.perf_counter()) > 0:
            time.sleep(wait)
        t0 = time.perf_counter()
        enc.encode_frames(pcm[i * CHUNK_BYTES : (i + 1) * CHUNK_BYTES])
        t1 = time.perf_counter()
        if (i + 1) % 4 == 0:  # this call completed an 80 ms Mimi frame
            res.times.append(t1 - t0)
            if pace and t1 > due + 4 * CHUNK_S:  # still busy when the next frame was due
                res.late += 1
        res.audio_s += CHUNK_S


def _run_decoder(
    dec: MimiDecoder, payloads: list[bytes], res: Result, start: float, pace: bool
) -> None:
    for i, payload in enumerate(payloads):
        due = start + (i + 1) * PAYLOAD_S  # a payload exists once its 320 ms were spoken
        if pace and (wait := due - time.perf_counter()) > 0:
            time.sleep(wait)
        t0 = time.perf_counter()
        dec.decode_frame(payload)
        t1 = time.perf_counter()
        res.times.append(t1 - t0)
        if pace and t1 > due + PAYLOAD_S:
            res.late += 1
        res.audio_s += PAYLOAD_S


def _bench(pool: MimiPool, n: int, seconds: float, pace: bool) -> list[Result]:
    models = [m for _ in range(n) if (m := pool.acquire()) is not None]
    if len(models) < n:
        raise RuntimeError(f"pool of {pool.size} could not hand out {n} models")
    # Warm up each model once (first call allocates buffers), then reset its streaming state.
    for i, model in enumerate(models):
        if i % 2 == 0:
            MimiEncoder(model=model).encode_frames(_audio(0.32, 99))
        else:
            MimiDecoder(model=model).decode_frame(_payloads(PAYLOAD_S, 99)[0])
        model.reset_streaming()

    results: list[Result] = []
    threads: list[threading.Thread] = []
    start = time.perf_counter() + 0.5
    for i, model in enumerate(models):
        if i % 2 == 0:
            res = Result(f"enc{i // 2}")
            args = (MimiEncoder(model=model), _audio(seconds, i), res, start, pace)
            threads.append(threading.Thread(target=_run_encoder, args=args))
        else:
            res = Result(f"dec{i // 2}")
            args = (MimiDecoder(model=model), _payloads(seconds, i), res, start, pace)
            threads.append(threading.Thread(target=_run_decoder, args=args))
        results.append(res)
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for model in models:
        pool.release(model)
    return results


def _peak_rss_mb() -> float | None:
    try:
        import resource
    except ImportError:  # Windows
        try:
            import psutil

            info = psutil.Process().memory_info()
            return getattr(info, "peak_wset", info.rss) / 2**20
        except (ImportError, AttributeError):
            return None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return (
        peak / 2**20 if sys.platform == "darwin" else peak / 2**10
    )  # bytes on macOS, KiB on Linux


def _report(n: int, results: list[Result], pace: bool) -> None:
    print(f"\n{n} streams ({'paced' if pace else 'unpaced'})")
    print(
        f"{'stream':8} {'unit':>6} {'p50 ms':>8} {'p95 ms':>8} {'max ms':>8} {'RTF':>6} {'late':>5}"
    )
    for r in results:
        unit = "80ms" if r.name.startswith("enc") else "320ms"
        ms = sorted(t * 1000 for t in r.times)
        p95 = ms[min(len(ms) - 1, int(0.95 * len(ms)))]
        # Encoder: only the frame-completing calls do work, so their sum is the compute time.
        rtf = sum(r.times) / r.audio_s
        print(
            f"{r.name:8} {unit:>6} {statistics.median(ms):8.1f} {p95:8.1f} {ms[-1]:8.1f} "
            f"{rtf:6.3f} {r.late:5d}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--streams", type=int, nargs="+", default=[2, 4])
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--no-pace", action="store_true", help="run as fast as possible")
    args = parser.parse_args()

    import torch

    pace = not args.no_pace
    print(
        f"device {default_device()}, torch {torch.__version__}, threads {torch.get_num_threads()}"
    )
    pool = MimiPool(size=max(args.streams))
    t0 = time.perf_counter()
    first = pool.acquire()
    assert first is not None
    pool.release(first)
    print(
        f"first model load {time.perf_counter() - t0:.1f} s, "
        f"RSS after load {_peak_rss_mb() or 0:.0f} MB"
    )
    for n in args.streams:
        _report(n, _bench(pool, n, args.seconds, pace), pace)
        rss = _peak_rss_mb()
        print(f"peak RSS so far {rss:.0f} MB" if rss is not None else "peak RSS unavailable")


if __name__ == "__main__":
    main()
