"""Issue #144: where tier 1's mouth-to-ear delay goes inside Kadem, stage by stage, on one machine.

Real relay (in-process, real link model), two real gateways (`kadem.gateway.app.Gateway`), real
Opus, and two fake phones in place of Asterisk. Kadem is off, so the call stays in tier 1 and no
model is loaded. Phone A says `--bursts` voice-like bursts with silence between them (each one is
its own VAD talk spurt): 0.6 s at 300 Hz, then 0.6 s at 600 Hz. Phone B records what it is played.

Times are `time.monotonic` of this process. Per burst, direction a-b:

  VAD + kodlama   mouth onset -> first audio frame of the spurt leaves gateway A (`_send_frame`)
  relay           -> gateway B takes that frame (`Receiver._take`): link queue + `latency_ms`
  alıcı           -> the onset is heard on phone B (reorder, decode, prebuffer, queued pre-roll)
  toplam (başlangıç)  mouth onset -> ear onset
  toplam (konuşma içi) 300 -> 600 Hz switch at the mouth -> at the ear: the delay that holds for
                       the rest of the spurt (with a real-time playout it equals the onset delay)

Phone B's ear clock: a frame is heard at max(its write time, the previous frame + 20 ms), like a
leg that plays at a steady 20 ms pace. Not included: Asterisk, AudioSocket TCP, SSH tunnels,
the PBX and the mobile networks (they come from the real tour).

Knobs (defaults = the code's values, relay latency = the stage's 20 ms): `--latency-ms` (relay
link), `--reorder-ms` and `--prebuffer-ms` (receiver), `--onset-ms` (VAD) and `--pad-ms` (sender
audio pre-roll before the onset), `--bitrate` and `--packets`
(Opus per frame; both outside the contract today, for the `ortak` proposal only), `--jitter-ms`
(extra in-order delay per frame before gateway B, like a tunnel over the Internet).

Usage: uv run python scripts/bench_tier1.py
       uv run python scripts/bench_tier1.py --label eski --latency-ms 80 --reorder-ms 80 \\
           --prebuffer-ms 100 --pad-ms 150
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import random
import socket
import statistics
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import av
import numpy as np
import uvicorn

from kadem.codecs import opus
from kadem.gateway import receiver as receiver_mod
from kadem.gateway import segmenter as segmenter_mod
from kadem.gateway import sender as sender_mod
from kadem.gateway.app import Gateway, GatewayConfig
from kadem.gateway.fakephone import dial_audiosocket
from kadem.gateway.leg import FRAME_BYTES, SAMPLE_RATE
from kadem.gateway.pairing import Route
from kadem.relay.server import Relay, create_app

FRAME_S = 0.02
LEAD_S = 2.0  # silence before the first burst: dial and pairing
HALF_S = 0.6  # each half of a burst
GAP_S = 1.6  # silence after a burst: longer than the VAD hangover (0.5 s)
TONES = (300.0, 600.0)
WIN = 160  # 20 ms analysis window at 8 kHz
HOP = 40  # 5 ms hop
LOUD = 1500.0  # tone amplitude that counts as heard (bursts are 2000-8000)


def burst() -> np.ndarray:
    """One voice-like burst: syllable-rate envelope, 300 Hz then 600 Hz (8 kHz float)."""
    n = int(SAMPLE_RATE * HALF_S)
    t = np.arange(n) / SAMPLE_RATE
    env = 0.25 + 0.75 * np.abs(np.sin(2 * np.pi * 4 * t))
    return np.concatenate([8000 * env * np.sin(2 * np.pi * hz * t) for hz in TONES])


def script(n_bursts: int) -> tuple[bytes, list[int]]:
    """Phone A's whole audio and the frame index where each burst starts."""
    parts, starts, frames = [], [], 0
    lead, gap, one = (int(s / FRAME_S) for s in (LEAD_S, GAP_S, 2 * HALF_S))
    parts.append(np.zeros(lead * WIN))
    frames += lead
    for _ in range(n_bursts):
        starts.append(frames)
        parts.append(burst())
        parts.append(np.zeros(gap * WIN))
        frames += one + gap
    pcm = np.clip(np.concatenate(parts), -32768, 32767).astype("<i2").tobytes()
    return pcm, starts


def tone_levels(pcm: bytes) -> np.ndarray:
    """(n_windows, 2) amplitude of the 300 and 600 Hz components, 20 ms windows every 5 ms."""
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    n = max(0, (x.size - WIN) // HOP + 1)
    t = np.arange(WIN) / SAMPLE_RATE
    windows = np.lib.stride_tricks.sliding_window_view(x, WIN)[::HOP][:n]
    out = np.zeros((n, len(TONES)))
    for j, hz in enumerate(TONES):
        re = (windows * np.cos(2 * np.pi * hz * t)).sum(axis=1)
        im = (windows * np.sin(2 * np.pi * hz * t)).sum(axis=1)
        out[:, j] = np.hypot(re, im) * 2 / WIN
    return out


@dataclass
class Phone:
    """A fake phone leg: says `pcm` at a steady 20 ms pace, records what it is played."""

    leg_id: str
    pcm: bytes = b""
    sent_at: list[float] = field(default_factory=list)  # yield time per frame index
    writes: list[tuple[float, int]] = field(default_factory=list)  # (write time, bytes)
    played: bytearray = field(default_factory=bytearray)
    hung_up: asyncio.Event = field(default_factory=asyncio.Event)

    async def frames(self) -> AsyncIterator[bytes]:
        due, pos = time.monotonic(), 0
        while not self.hung_up.is_set():
            frame = self.pcm[pos : pos + FRAME_BYTES].ljust(FRAME_BYTES, b"\0")
            pos += FRAME_BYTES
            self.sent_at.append(time.monotonic())
            yield frame
            due += FRAME_S
            await asyncio.sleep(max(0.0, due - time.monotonic()))

    async def play(self, pcm: bytes) -> None:
        self.writes.append((time.monotonic(), len(pcm)))
        self.played += pcm

    async def hangup(self) -> None:
        self.hung_up.set()

    def ear_time(self, sample: int) -> float:
        """When `sample` of the played stream is heard (steady 20 ms playback from each write)."""
        heard, pos = 0.0, 0
        for t, n in self.writes:
            heard = max(t, heard + FRAME_S) if pos else t
            if sample < pos + n // 2:
                return heard + (sample - pos) / SAMPLE_RATE
            pos += n // 2
        return float("nan")


@dataclass
class Probe:
    """Timing hooks: audio frames leaving gateway A, frames taken by gateway B."""

    sent: dict[int, float] = field(default_factory=dict)  # a-b seq -> time
    taken: dict[int, float] = field(default_factory=dict)
    receivers: list[Any] = field(default_factory=list)


def install(args: argparse.Namespace, probe: Probe) -> None:
    """Patch the knobs and the timing hooks in (bench only, nothing is written)."""
    opus.BITRATE = args.bitrate
    opus.PACKETS_PER_FRAME = args.packets
    sender_mod.TIER_FRAME_PCM[1] = opus.PACKET_BYTES_PCM * args.packets
    sender_mod.PREROLL_FRAMES = round((args.pad_ms + args.onset_ms) / 20)  # audio pre-roll only
    seg_init = segmenter_mod.Segmenter.__init__

    def segmenter(self: Any, sample_rate: int, **kw: Any) -> None:
        kw.setdefault("onset_s", args.onset_ms / 1000)
        seg_init(self, sample_rate, **kw)

    segmenter_mod.Segmenter.__init__ = segmenter  # type: ignore[method-assign]
    if args.no_vad:  # every frame counts as voiced: audio flows all the time, like a plain call
        segmenter_mod.VAD_ABS_DB = segmenter_mod.NOISE_MARGIN_DB = -1e9
    if args.opus_cutoff:

        def encoder(self: Any) -> None:  # `OpusEncoder.__init__` with a band limit (`cutoff`)
            ctx = av.CodecContext.create("libopus", "w")
            ctx.sample_rate, ctx.layout, ctx.format = opus.SAMPLE_RATE, "mono", "s16"
            ctx.bit_rate = opus.BITRATE
            ctx.options = {
                "application": "voip",
                "frame_duration": "20",
                "cutoff": str(args.opus_cutoff),
            }
            ctx.open()
            self._ctx, self._buf, self._pts, self._pending = ctx, bytearray(), 0, []

        opus.OpusEncoder.__init__ = encoder  # type: ignore[method-assign]

    send_frame = sender_mod.SenderLeg._send_frame

    async def sent(self: Any, kind: str, payload: bytes) -> None:
        await send_frame(self, kind, payload)
        if self.call_id.endswith("-a-b") and kind == "audio":
            probe.sent[self._seq] = time.monotonic()

    sender_mod.SenderLeg._send_frame = sent  # type: ignore[method-assign]

    rx_init = receiver_mod.Receiver.__init__

    def rx(self: Any, *a: Any, **kw: Any) -> None:
        rx_init(self, *a, **kw)
        self.reorder.wait_s = args.reorder_ms / 1000
        self.playout.prebuffer_s = args.prebuffer_ms / 1000
        if args.comfort_db is not None:
            self.playout._comfort = 10 ** (args.comfort_db / 20) * 32768
        probe.receivers.append(self)

    receiver_mod.Receiver.__init__ = rx  # type: ignore[method-assign]

    take = receiver_mod.Receiver._take

    def taken(self: Any, frame: Any) -> None:
        if self.call_id.endswith("-a-b") and frame.kind == "audio":
            probe.taken[frame.seq] = time.monotonic()
        take(self, frame)

    receiver_mod.Receiver._take = taken  # type: ignore[method-assign]

    if args.jitter_ms > 0:
        handle = receiver_mod.Receiver.handle_binary
        rng = random.Random(7)
        last: dict[int, float] = {}

        async def jittered(self: Any, data: bytes) -> None:
            loop = asyncio.get_running_loop()
            due = max(last.get(id(self), 0.0), loop.time() + rng.uniform(0, args.jitter_ms / 1000))
            last[id(self)] = due

            async def later() -> None:
                await asyncio.sleep(max(0.0, due - loop.time()))
                await handle(self, data)

            asyncio.get_running_loop().create_task(later())

        receiver_mod.Receiver.handle_binary = jittered  # type: ignore[method-assign]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def dial_as(phone: Phone, pcm: bytes, port: int) -> None:
    """`fakephone.dial_audiosocket` for `phone`: what the gateway played lands in `played`."""
    phone.played += await dial_audiosocket(pcm, port=port)


async def until(cond: Any, timeout: float = 10.0) -> None:
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.02)


async def talk(
    args: argparse.Namespace, pcm: bytes, *, kadem: bool = False
) -> tuple[Phone, Phone, list[float]]:
    """One call: phone A (on gateway A) says `pcm`, which must start with `LEAD_S` of silence;
    phone B is silent. Returns both phones and the relay's a-b `delay_ms_p50` samples. With
    `kadem`, gateway A loads Whisper first and sends utterance packets beside the audio."""
    relay = Relay()
    for name in ("a-b", "b-a"):
        relay.link(name).update(relay.clock(), link_kbps=args.link_kbps, latency_ms=args.latency_ms)
    server = uvicorn.Server(uvicorn.Config(create_app(relay), port=0, log_level="warning"))
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    url, phones_as = f"ws://127.0.0.1:{port}", getattr(args, "audiosocket", False)
    audio = (free_port(), free_port())
    routes = (("a", "b", Route("a", "call", "b")), ("b", "a", Route("b", "meet")))
    gws = [
        Gateway(GatewayConfig(n, f, r, kadem=kadem, relay_url=url, audio_port=ap))
        for (n, f, r), ap in zip(routes, audio, strict=True)
    ]
    tasks = [asyncio.create_task(gw.run(warm=False, serve_phones=phones_as)) for gw in gws]
    phone_a, phone_b = Phone("leg-a", pcm), Phone("leg-b")
    p50s: list[float] = []
    try:
        for gw in gws:
            await asyncio.wait_for(gw.connected.wait(), 5)
        if kadem:
            await gws[0].text.warm_up()
        if phones_as:  # the PBX's part: B waits silent for the whole call, then A says `pcm`
            silent = bytes(len(pcm) + 4 * SAMPLE_RATE)  # outlasts A; ends when A hangs up
            calls = [asyncio.create_task(dial_as(phone_b, silent, audio[1]))]
        else:
            calls = [asyncio.create_task(gws[1].handle_phone(phone_b))]
        await until(lambda: gws[1].pairing.waiting)
        t_dial = time.monotonic()
        if phones_as:
            calls.append(asyncio.create_task(dial_as(phone_a, pcm, audio[0])))
        else:
            calls.append(asyncio.create_task(gws[0].handle_phone(phone_a)))
        await until(lambda: len(relay.calls) == 2 and gws[0].inbound and gws[1].inbound)
        if time.monotonic() - t_dial > LEAD_S - 0.3:
            raise RuntimeError("pairing took longer than the lead silence")
        end = t_dial + len(pcm) / 2 / SAMPLE_RATE + 1.0
        while time.monotonic() < end:
            await asyncio.sleep(0.5)
            win = relay.stats()["links"]["a-b"]["window"]
            if win.get("delay_ms_p50") is not None:
                p50s.append(win["delay_ms_p50"])
        await phone_a.hangup()
        await asyncio.gather(*calls, return_exceptions=True)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        server.should_exit = True
        await serving
    return phone_a, phone_b, p50s


async def run(args: argparse.Namespace) -> dict[str, Any]:
    probe = Probe()
    install(args, probe)
    pcm, starts = script(args.bursts)
    phone_a, phone_b, p50s = await talk(args, pcm)
    return analyse(args, phone_a, phone_b, starts, probe, p50s)


def analyse(
    args: argparse.Namespace,
    phone_a: Phone,
    phone_b: Phone,
    starts: list[int],
    probe: Probe,
    p50s: list[float],
) -> dict[str, Any]:
    levels = tone_levels(bytes(phone_b.played))
    rows: list[dict[str, float]] = []
    sent = sorted(probe.sent.items(), key=lambda kv: kv[1])
    for k in starts:
        if k + int(2 * HALF_S / FRAME_S) >= len(phone_a.sent_at):
            continue
        mouth = phone_a.sent_at[k]  # the frame's audio is in the gateway from this moment
        switch = phone_a.sent_at[k + int(HALF_S / FRAME_S)]
        tx = next(((s, t) for s, t in sent if t >= mouth), None)
        if tx is None:
            continue
        seq, t_tx = tx
        t_rx = probe.taken.get(seq, float("nan"))
        on = off = None
        for i in range(levels.shape[0]):
            at = phone_b.ear_time(i * HOP + WIN // 2)
            if at < mouth:
                continue
            lo, hi = levels[i]
            if on is None and lo > LOUD:
                on = at
            if on is not None and hi > LOUD and hi > lo:
                off = at
                break
        if on is None or off is None:
            continue
        rows.append(
            {
                "vad": t_tx - mouth,
                "relay": t_rx - t_tx,
                "rx": on - t_rx,
                "onset": on - mouth,
                "steady": off - switch,
            }
        )
    rx = probe.receivers
    return {
        "rows": rows,
        "relay_p50": statistics.median(p50s) if p50s else float("nan"),
        "underruns": sum(r.playout.underruns for r in rx),
        "lost": sum(r.reorder.lost for r in rx),
    }


def ms(values: list[float]) -> str:
    if not values:
        return "-"
    med = statistics.median(values) * 1000
    hi = max(values) * 1000
    return f"{med:.0f} ({hi:.0f})"


def knobs(p: argparse.ArgumentParser) -> None:
    """The bench's knobs, also used by `diag_tier1.py`."""
    p.add_argument("--label", default="main")
    p.add_argument("--link-kbps", type=float, default=64.0)
    p.add_argument("--latency-ms", type=int, default=20)
    p.add_argument("--reorder-ms", type=int, default=round(receiver_mod.Reorder().wait_s * 1000))
    prebuffer_ms = round(receiver_mod.Playout().prebuffer_s * 1000)
    p.add_argument("--prebuffer-ms", type=int, default=prebuffer_ms)
    p.add_argument("--onset-ms", type=int, default=round(segmenter_mod.ONSET_S * 1000))
    p.add_argument("--pad-ms", type=int, default=round(sender_mod.AUDIO_PAD_S * 1000))
    p.add_argument("--bitrate", type=int, default=opus.BITRATE)
    p.add_argument("--packets", type=int, default=opus.PACKETS_PER_FRAME)
    p.add_argument("--jitter-ms", type=int, default=0)
    p.add_argument("--opus-cutoff", type=int, default=0, help="Opus band limit in Hz (0: none)")
    p.add_argument("--comfort-db", type=float, default=None, help="comfort noise dBFS")
    p.add_argument("--no-vad", action="store_true", help="send audio all the time")
    p.add_argument(
        "--audiosocket", action="store_true", help="phones over AudioSocket TCP, as from Asterisk"
    )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    knobs(p)
    p.add_argument("--bursts", type=int, default=8)
    args = p.parse_args()
    out = asyncio.run(run(args))
    rows = out["rows"]
    col = {k: ms([r[k] for r in rows]) for k in ("vad", "relay", "rx", "onset", "steady")}
    setting = (
        f"latency {args.latency_ms}, reorder {args.reorder_ms}, prebuffer {args.prebuffer_ms}, "
        f"onset {args.onset_ms}, pad {args.pad_ms}, {args.bitrate // 1000} kbps x{args.packets}, "
        f"jitter {args.jitter_ms}"
    )
    print(
        "| ayar | VAD + kodlama | relay | alıcı | toplam başlangıç | toplam konuşma içi "
        "| relay p50 | ölçülen | boşalma | kayıp |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|")
    print(
        f"| {args.label}: {setting} | {col['vad']} | {col['relay']} | {col['rx']} | {col['onset']} "
        f"| {col['steady']} | {out['relay_p50']:.0f} | {len(rows)}/{args.bursts} "
        f"| {out['underruns']} | {out['lost']} |"
    )


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        main()
