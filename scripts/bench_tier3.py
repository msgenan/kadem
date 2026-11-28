# pyright: reportMissingImports=false
"""Issue #130: where tier 3's end-to-end delay goes, stage by stage, on one machine.

Real run, real clock, real models: a relay, two gateways (`python -m kadem.gateway`, Whisper,
Piper and Mimi loaded as usual) and two fake phones on AudioSocket. The links a-b and b-a are set
to 1 kbps, so the calls end up in tier 3 (text packets, Piper at the far side). Each phone says
Piper-made Turkish sentences at fixed times; the far phone records what it hears.

Each gateway runs in its own process with timing hooks around the real methods (no logic
changed), which write one JSON line per event with the wall clock (`time.time`, shared by every
process on the machine). Per utterance the stages are:

  konuşma sonu   last voiced 20 ms frame the speaking phone sent
  VAD            -> the segmenter ends the utterance (`SenderLeg._transcribe`)
  STT kuyruk     -> Whisper's thread starts (`TextChannel._build`; waits on the FIFO lock)
  Whisper        -> the backend's `transcribe` returns
  paket          -> prosody and AnlamPacket built
  gönder         -> the frame is written to the relay (`SenderLeg._send_frame`)
  relay          -> the far gateway takes the frame (`Receiver._take`): link queue + latency
  alıcı kuyruk   -> Piper starts (`Speaker.speak`)
  Piper          -> Piper returns the whole utterance
  oynatma        -> the playout gives its first TTS frame to the leg (prebuffer, 20 ms tick)
  telefon        -> the far phone receives its first loud frame

Scenarios: `alternate` (A and B take turns, one direction at a time), `overlap` (both speak at
the same moment, two Whispers and two Pipers at once). `--stress N` adds N busy CPU processes.

Usage: uv run python scripts/bench_tier3.py run --scenario alternate
       uv run python scripts/bench_tier3.py run --scenario overlap --stress 8 --out recordings/b3
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import functools
import json
import math
import multiprocessing as mp
import os
import signal
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

RELAY_PORT = 17630
AUDIO_PORTS = {"a": 17632, "b": 17633}
LINK_KBPS = 1.0
PHONE_SR = 8000
FRAME_S = 0.02
FRAME_BYTES = 320  # 20 ms of 8 kHz s16le
LOUD_DB = -35.0  # a received frame this loud is speech (comfort noise is -62 dBFS)
SPEECH_DB = -40.0  # a sent frame this loud counts as voiced, for the end of speech
LEAD_S = 8.0  # silence before the first sentence: dial, pairing, tier steps

SENTENCES = (
    "Enkaz altında iki kişi var, sesleri geliyor.",
    "Yaralının nefes alıp almadığını kontrol edin.",
    "Bina tamamen çöktü, yardım gönderin lütfen.",
    "Ambulans yola çıktı, on dakika içinde orada.",
)

# (seconds after the phone starts, sentence index) per phone
SCENARIOS: dict[str, dict[str, list[tuple[float, int]]]] = {
    "alternate": {
        "a": [(LEAD_S, 0), (LEAD_S + 28, 2)],
        "b": [(LEAD_S + 14, 1), (LEAD_S + 42, 3)],
    },
    "overlap": {
        "a": [(LEAD_S, 0), (LEAD_S + 18, 2)],
        "b": [(LEAD_S, 1), (LEAD_S + 18, 3)],
    },
}
TAIL_S = 16.0  # silence after the last sentence, so its TTS arrives before the hangup

STAGES = (
    ("VAD", "speech_end", "vad_end"),
    ("STT kuyruk", "vad_end", "stt_start"),
    ("Whisper", "stt_start", "whisper_end"),
    ("paket", "whisper_end", "stt_end"),
    ("gönder", "stt_end", "packet_sent"),
    ("relay", "packet_sent", "rx"),
    ("alıcı kuyruk", "rx", "tts_start"),
    ("Piper", "tts_start", "tts_end"),
    ("oynatma", "tts_end", "play_start"),
    ("telefon", "play_start", "phone_onset"),
)


# --- gateway process with timing hooks ---------------------------------------------------------


class EventLog:
    def __init__(self, path: Path, gw: str) -> None:
        self._file = path.open("a", encoding="utf-8")
        self._lock = threading.Lock()
        self.gw = gw

    def __call__(self, ev: str, **kw: Any) -> None:
        line = json.dumps({"t": time.time(), "gw": self.gw, "ev": ev, **kw})
        with self._lock:
            self._file.write(line + "\n")
            self._file.flush()


def _hook(cls: Any, name: str, make: Callable[[Callable[..., Any]], Callable[..., Any]]) -> None:
    orig = getattr(cls, name)
    setattr(cls, name, functools.wraps(orig)(make(orig)))


def install_hooks(log: EventLog) -> None:
    from kadem.codecs import stt, tts
    from kadem.edge.meaning import TextChannel
    from kadem.gateway.playout import Playout
    from kadem.gateway.receiver import Receiver
    from kadem.gateway.sender import SenderLeg

    def transcribe(orig: Callable[..., Any]) -> Callable[..., Any]:
        def run(self: Any, speech: Any) -> None:
            log("vad_end", call=self.call_id, audio_s=speech.audio.size / PHONE_SR)
            orig(self, speech)

        return run

    def build(orig: Callable[..., Any]) -> Callable[..., Any]:
        def run(self: Any, pcm: bytes, location: Any) -> Any:
            log("stt_start", audio_s=len(pcm) / 2 / PHONE_SR)
            out = orig(self, pcm, location)
            log("stt_end", ok=out is not None)
            return out

        return run

    def whisper(orig: Callable[..., Any]) -> Callable[..., Any]:
        def run(self: Any, audio16k: np.ndarray) -> Any:
            log("whisper_start", audio_s=audio16k.size / 16_000)
            out = orig(self, audio16k)
            log("whisper_end")
            return out

        return run

    def send_frame(orig: Callable[..., Any]) -> Callable[..., Any]:
        async def run(self: Any, kind: str, payload: bytes) -> None:
            if kind == "utterance":
                log("packet_sent", call=self.call_id, tier=self.tier, bytes=len(payload))
            await orig(self, kind, payload)

        return run

    def take(orig: Callable[..., Any]) -> Callable[..., Any]:
        def run(self: Any, frame: Any) -> None:
            if frame.kind == "utterance":
                log("rx", call=self.call_id, tier=frame.tier, bytes=len(frame.payload))
            orig(self, frame)

        return run

    def speak(orig: Callable[..., Any]) -> Callable[..., Any]:
        def run(self: Any, text: str, prosody: Any = None) -> bytes:
            log("tts_start", chars=len(text))
            out = orig(self, text, prosody)
            log("tts_end", audio_s=len(out) / 2 / 24_000)
            return out

        return run

    def pull(orig: Callable[..., Any]) -> Callable[..., Any]:
        def run(self: Any, now: float) -> tuple[bytes, bool]:
            pcm, speech = orig(self, now)
            if speech and not getattr(self, "_bench_speech", False):
                log("play_start")
            self._bench_speech = speech
            return pcm, speech

        return run

    _hook(SenderLeg, "_transcribe", transcribe)
    _hook(TextChannel, "_build", build)
    _hook(stt.MlxBackend, "transcribe", whisper)
    _hook(stt.FasterWhisperBackend, "transcribe", whisper)
    _hook(SenderLeg, "_send_frame", send_frame)
    _hook(Receiver, "_take", take)
    _hook(tts.Speaker, "speak", speak)
    _hook(Playout, "pull", pull)


def run_gateway(events: Path, argv: list[str]) -> None:
    name = argv[argv.index("--name") + 1]
    install_hooks(EventLog(events, name))
    if wt := os.environ.get("KADEM_BENCH_WORD_TIMESTAMPS"):
        from kadem.codecs import stt

        stt.WORD_TIMESTAMPS = wt == "on"
    from kadem.gateway.__main__ import main

    main(argv)


# --- the run -----------------------------------------------------------------------------------


@dataclass
class PhoneResult:
    start: float = 0.0  # wall time of the first frame sent
    speech_end: list[float] = field(default_factory=list)  # wall time per sentence
    received: list[tuple[float, float]] = field(default_factory=list)  # (wall time, dBFS)


def say(text: str) -> tuple[bytes, float]:
    """Piper's Turkish voice at 8 kHz and the offset of its last voiced frame."""
    from kadem.codecs.audio import resample, to_float, to_int16
    from kadem.codecs.tts import Speaker

    audio = resample(to_float(_speaker(Speaker).speak(text)), 24_000, PHONE_SR)
    db = _frame_db(audio)
    voiced = np.flatnonzero(db > SPEECH_DB)
    return to_int16(audio).tobytes(), (int(voiced[-1]) + 1) * FRAME_S if voiced.size else 0.0


@functools.cache
def _speaker(cls: Any) -> Any:
    return cls()


def _frame_db(audio: np.ndarray) -> np.ndarray:
    per = FRAME_BYTES // 2
    frames = audio[: audio.size // per * per].reshape(-1, per).astype(np.float64)
    rms = np.sqrt(np.mean(frames**2, axis=1))
    return 20 * np.log10(np.maximum(rms, 1e-9))


def build_phone(
    plan: list[tuple[float, int]], clips: list[tuple[bytes, float]], total: float
) -> bytes:
    pcm = bytearray(round(total * PHONE_SR) * 2)
    for t, i in plan:
        at = round(t / FRAME_S) * FRAME_BYTES
        clip = clips[i][0]
        pcm[at : at + len(clip)] = clip
    return bytes(pcm)


async def dial(port: int, pcm: bytes, result: PhoneResult, start_at: float) -> None:
    """Play the PBX like `fakephone.dial_audiosocket`, with a wall-clock stamp per frame."""
    from kadem.gateway.audiosocket import KIND_AUDIO, KIND_HANGUP, KIND_UUID, encode, read_message

    reader, writer = await asyncio.open_connection("127.0.0.1", port)

    async def receive() -> None:
        while (msg := await read_message(reader)) is not None:
            if msg.kind == KIND_AUDIO:
                f = np.frombuffer(msg.payload, dtype=np.int16).astype(np.float64) / 32768
                db = 20 * math.log10(max(float(np.sqrt(np.mean(f**2))) if f.size else 0, 1e-9))
                result.received.append((time.time(), db))
            elif msg.kind == KIND_HANGUP:
                return

    rx = asyncio.create_task(receive())
    loop = asyncio.get_running_loop()
    await asyncio.sleep(max(0.0, start_at - time.time()))
    writer.write(encode(KIND_UUID, uuid.uuid4().bytes))
    due = loop.time()
    result.start = time.time()
    for i in range(0, len(pcm), FRAME_BYTES):
        if rx.done():
            break
        writer.write(encode(KIND_AUDIO, pcm[i : i + FRAME_BYTES].ljust(FRAME_BYTES, b"\0")))
        await writer.drain()
        due += FRAME_S
        await asyncio.sleep(max(0.0, due - loop.time()))
    with contextlib.suppress(ConnectionError):
        writer.write(encode(KIND_HANGUP))
        await writer.drain()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(rx, 3.0)
    rx.cancel()
    writer.close()


def _http(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    req = urllib.request.Request(
        f"http://127.0.0.1:{RELAY_PORT}{path}",
        data=None if body is None else json.dumps(body).encode(),
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=2) as resp:
        return json.loads(resp.read())


def _wait_for(check: Callable[[], bool], timeout: float, what: str) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with contextlib.suppress(Exception):
            if check():
                return
        time.sleep(0.25)
    raise RuntimeError(f"timed out waiting for {what}")


def _burn() -> None:
    while True:
        pass


def _port_free(port: int) -> bool:
    import socket

    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) != 0


def run(args: argparse.Namespace) -> None:
    busy = [p for p in (RELAY_PORT, *AUDIO_PORTS.values()) if not _port_free(p)]
    if busy:  # never dial into another session's gateway
        raise SystemExit(f"ports in use: {busy}")
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    events = out / "events.jsonl"
    events.unlink(missing_ok=True)
    plan = SCENARIOS[args.scenario]
    print("making the sentences with Piper ...", flush=True)
    clips = [say(s) for s in SENTENCES]
    total = max(t for g in "ab" for t, _ in plan[g]) + TAIL_S  # both phones stay up to the end
    phones = {g: build_phone(plan[g], clips, total) for g in "ab"}

    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    if args.word_timestamps:
        env["KADEM_BENCH_WORD_TIMESTAMPS"] = args.word_timestamps
    procs: list[subprocess.Popen[bytes]] = []
    burners: list[mp.Process] = []
    try:
        relay_env = {**env, "KADEM_RELAY_HOST": "127.0.0.1", "KADEM_RELAY_PORT": str(RELAY_PORT)}
        relay_log = (out / "relay.log").open("wb")
        procs.append(
            subprocess.Popen(
                [sys.executable, "-m", "kadem.relay"],
                env=relay_env,
                stdout=relay_log,
                stderr=subprocess.STDOUT,
            )
        )
        _wait_for(lambda: bool(_http("GET", "/api/links") is not None), 30, "the relay")
        for link in ("a-b", "b-a"):
            _http("PUT", f"/api/links/{link}", {"link_kbps": LINK_KBPS})
        logs = {}
        for g, far in (("a", "b"), ("b", "a")):
            logs[g] = out / f"gw-{g}.log"
            argv = [
                *("--name", g, "--peer-to", far),
                *("--audio-port", str(AUDIO_PORTS[g])),
                *("--relay", f"ws://127.0.0.1:{RELAY_PORT}"),
            ]
            cmd = [sys.executable, __file__, "gateway", "--events", str(events), "--", *argv]
            procs.append(
                subprocess.Popen(cmd, env=env, stdout=logs[g].open("wb"), stderr=subprocess.STDOUT)
            )
        print("warming the gateways (Whisper, Mimi, Piper) ...", flush=True)
        for g in "ab":
            _wait_for(lambda g=g: "phones on" in logs[g].read_text(errors="replace"), 300, g)
        for _ in range(args.stress):
            p = mp.Process(target=_burn, daemon=True)
            p.start()
            burners.append(p)
        load = os.getloadavg()
        print(
            f"calling ({args.scenario}, stress {args.stress}, load {load[0]:.1f}) ...", flush=True
        )
        results = {g: PhoneResult() for g in "ab"}
        t0 = time.time() + 1.0

        async def both() -> None:
            await asyncio.gather(
                dial(AUDIO_PORTS["b"], phones["b"], results["b"], t0),  # meet side waits first
                dial(AUDIO_PORTS["a"], phones["a"], results["a"], t0 + 0.3),
            )

        asyncio.run(both())
        load_end = os.getloadavg()
    finally:
        for p in burners:
            p.kill()
        for p in reversed(procs):
            p.send_signal(signal.SIGINT)
        for p in procs:
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()

    for g in "ab":
        res = results[g]
        res.speech_end = [res.start + t + clips[i][1] for t, i in plan[g]]
    rows = analyse([json.loads(x) for x in events.read_text().splitlines()], results)
    meta = {
        "scenario": args.scenario,
        "stress": args.stress,
        "word_timestamps": args.word_timestamps or "default",
        "load_start": load,
        "load_end": load_end,
        "speech_s": [round(c[1], 2) for c in clips],
    }
    (out / "result.json").write_text(json.dumps({"meta": meta, "rows": rows}, indent=1))
    print(report(meta, rows))


def analyse(events: list[dict[str, Any]], phones: dict[str, PhoneResult]) -> list[dict[str, Any]]:
    """One row per sentence: the wall time of every stage, matched in order after the previous."""
    by_gw: dict[str, list[dict[str, Any]]] = {"a": [], "b": []}
    for e in sorted(events, key=lambda e: e["t"]):
        by_gw[e["gw"]].append(e)

    def after(gw: str, ev: str, t: float) -> float | None:
        return next((e["t"] for e in by_gw[gw] if e["ev"] == ev and e["t"] >= t), None)

    rows = []
    for src, dst in (("a", "b"), ("b", "a")):
        for k, end in enumerate(phones[src].speech_end):
            t: dict[str, float | None] = {"speech_end": end}
            prev: float | None = end - 0.1
            for ev in ("vad_end", "stt_start", "whisper_end", "stt_end", "packet_sent"):
                t[ev] = prev = None if prev is None else after(src, ev, prev)
            for ev in ("rx", "tts_start", "tts_end", "play_start"):
                t[ev] = prev = None if prev is None else after(dst, ev, prev)
            onset = None
            if prev is not None:
                onset = next(
                    (w for w, db in phones[dst].received if w >= prev - 0.05 and db > LOUD_DB),
                    None,
                )
            t["phone_onset"] = onset
            stages = {
                name: None if t[a] is None or t[b] is None else round(t[b] - t[a], 3)  # type: ignore[operator]
                for name, a, b in STAGES
            }
            total = None if onset is None else round(onset - end, 3)
            rows.append({"dir": f"{src}->{dst}", "n": k + 1, "stages": stages, "total": total})
    return rows


def report(meta: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    names = [s[0] for s in STAGES]
    head = "| yön | # | " + " | ".join(names) + " | toplam |"
    lines = [
        f"Senaryo `{meta['scenario']}`, stres {meta['stress']}, "
        f"word_timestamps {meta['word_timestamps']}, yük ortalaması "
        f"{meta['load_start'][0]:.1f} -> {meta['load_end'][0]:.1f}, cümle konuşma süreleri "
        f"{meta['speech_s']} s",
        "",
        head,
        "|" + "---|" * (len(names) + 3),
    ]

    def cell(v: float | None) -> str:
        return "-" if v is None else f"{v:.2f}"

    for r in rows:
        vals = " | ".join(cell(r["stages"][n]) for n in names)
        lines.append(f"| {r['dir']} | {r['n']} | {vals} | {cell(r['total'])} |")
    for d in ("a->b", "b->a"):
        mine = [r for r in rows if r["dir"] == d]
        meds = []
        for n in [*names, "total"]:
            vs = [r["total"] if n == "total" else r["stages"][n] for r in mine]
            vs = [v for v in vs if v is not None]
            meds.append(cell(statistics.median(vs)) if vs else "-")
        lines.append(f"| {d} | med | " + " | ".join(meds) + " |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="mode", required=True)
    r = sub.add_parser("run")
    r.add_argument("--scenario", choices=sorted(SCENARIOS), default="alternate")
    r.add_argument("--stress", type=int, default=0, help="busy CPU processes during the call")
    r.add_argument("--out", type=Path, default=Path("recordings/bench_tier3"))
    r.add_argument(
        "--word-timestamps", choices=("on", "off"), help="override stt.WORD_TIMESTAMPS for the run"
    )
    g = sub.add_parser("gateway")
    g.add_argument("--events", type=Path, required=True)
    g.add_argument("argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.mode == "run":
        run(args)
    else:
        run_gateway(args.events, [a for a in args.argv if a != "--"])


if __name__ == "__main__":
    main()
