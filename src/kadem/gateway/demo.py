"""`python -m kadem.gateway.demo`: one-button dial-out and one-command setup for the demo (#150).

Subcommands (default `serve`):
  serve     the control process, on 127.0.0.1 only, port `KADEM_DEMO_PORT` (default 8700):
              GET  /api/demo/status   relay, gateway A, gateway B, both tunnels, PBX and the call,
                                      each `ok` / `down` with a short reason
              POST /api/demo/call     only when every check is ok and no call is up: runs
                                      `/etc/kadem/call.sh pair` on the server (202; 409 while a
                                      call is up, so one press is one pair of real calls; 503 if
                                      something is down)
                                      `?mode=direct` runs `call.sh direct` instead: the
                                      comparison call, both phones bridged in Asterisk without
                                      Kadem (#172); it needs only the PBX, not relay or gateways
              POST /api/demo/hangup   stops call.sh and hangs up every channel on the server
  status    print the same status once
  prepare   start what is not running yet (the ssh tunnel: relay 8800 in, AudioSocket 9092 out;
            gateway A; the control process), wait until they are up, print the status
  stop      stop what `prepare` started (pids in out/demo/procs.json)

`--fake` puts a local stand-in in the server's place, for development without a PBX: `prepare`
starts a local relay and both gateways, and a call dials them with fake phones (silence, or
`--fake-wav`) instead of running call.sh. Tunnels and the PBX are reported as up.

The server comes from `KADEM_SERVER_HOST` (environment, or `.env` in the working directory), the
ssh user from `KADEM_SERVER_SSH_USER` (default root), the key from `KADEM_SERVER_SSH_KEY` (default
~/.ssh/kadem_server). Numbers and passwords stay on the server: the Mac only starts call.sh and
reads counts back. ssh's own error text (it holds the server's address) is never read; reasons say
what failed, not where.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import math
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from kadem.edge import relay_client as rc
from kadem.gateway import logsafe
from kadem.gateway.pacing import fine_timer

log = logging.getLogger("kadem.gateway.demo")

DEFAULT_PORT = 8700
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})
LOCAL_ORIGIN = r"https?://(127\.0\.0\.1|localhost)(:\d{1,5})?"
RELAY_PORT = 8800
PORT_A, PORT_B = 9092, 9093  # AudioSocket on the server: gateway A's and B's tunnel
CALL_SH = "/etc/kadem/call.sh"
STATUS_CACHE_S = 1.0  # status polls within this share one probe
PROBE_TIMEOUT_S = 8.0
PAIR_TIMEOUT_S = 75.0  # call.sh waits up to 45 s for phone A to answer
HANGUP_TIMEOUT_S = 10.0
RELAY_TIMEOUT_S = 2.0
FAKE_TALK_S = 120.0  # how long a fake phone stays on the line without --fake-wav
STATE_DIR = Path("out") / "demo"
STATE_FILE = STATE_DIR / "procs.json"
READY_TIMEOUT_S = 120.0  # gateway A warms Whisper, Mimi and Piper before it joins the relay

# On the server: what listens on 9092/9093, whether Asterisk answers, how many channels are up
# (any channel: the server carries no other calls) and whether a call.sh is running. Only these
# counts come back; `[/]` and `[.]` keep the patterns from matching this command's own line.
PROBE_CMD = "\n".join(
    [
        f"ss -ltnH '( sport = :{PORT_A} or sport = :{PORT_B} )' | awk '{{print \"listen \" $4}}'",
        "if asterisk -rx 'core show uptime' >/dev/null 2>&1;"
        " then echo 'pbx up'; else echo 'pbx down'; fi",
        "echo \"channels $(asterisk -rx 'core show channels concise' 2>/dev/null | grep -c .)\"",
        "echo \"dialer $(pgrep -fc '[/]etc/kadem/call[.]sh')\"",
    ]
)
HANGUP_CMD = (
    "pkill -f '[/]etc/kadem/call[.]sh';"
    " if asterisk -rx 'channel request hangup all' >/dev/null 2>&1;"
    " then echo 'sunucuda aramalar kapatıldı'; else echo 'asterisk cevap vermedi'; fi"
)

CallState = Literal["idle", "dialing", "active", "unknown"]
CallMode = Literal["pair", "direct"]  # call.sh's subcommand: through Kadem, or bridged without it


# --- probes and status (pure) ----------------------------------------------------------------


@dataclass(frozen=True)
class Check:
    ok: bool
    detail: str

    def as_dict(self) -> dict[str, str]:
        return {"state": "ok" if self.ok else "down", "detail": self.detail}


@dataclass(frozen=True)
class RelayProbe:
    reachable: bool
    detail: str = ""
    peers: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ServerProbe:
    reachable: bool
    detail: str = ""
    listening: frozenset[str] = frozenset()  # local addresses on 9092/9093, "127.0.0.1:9092"
    pbx_up: bool = False
    channels: int = 0
    dialer: bool = False  # a call.sh is running on the server


def parse_probe(text: str) -> ServerProbe:
    """`PROBE_CMD`'s output as a `ServerProbe`; a cut-off answer counts as unreachable."""
    listening: set[str] = set()
    values: dict[str, str] = {}
    for line in text.splitlines():
        key, _, value = line.strip().partition(" ")
        if key == "listen":
            listening.add(value.strip())
        elif key in ("pbx", "channels", "dialer"):
            values[key] = value.strip()
    try:
        channels, dialers = int(values["channels"]), int(values["dialer"])
        pbx = values["pbx"]
    except (KeyError, ValueError):
        return ServerProbe(False, "sunucudan eksik cevap")
    return ServerProbe(True, "", frozenset(listening), pbx == "up", channels, dialers > 0)


def parse_stats(body: bytes) -> RelayProbe:
    """The relay's `GET /api/stats`: the peers that send metrics are the connected gateways."""
    try:
        stats = json.loads(body)
    except ValueError:
        stats = None
    peers = stats.get("peers") if isinstance(stats, dict) else None
    if not isinstance(peers, dict):
        return RelayProbe(False, "relay'den bozuk cevap")
    return RelayProbe(True, "", frozenset(str(p) for p in peers))


def stats_url(relay_url: str) -> str:
    """`ws://host:8800[/ws/peer]` -> `http://host:8800/api/stats`."""
    parts = urlsplit(relay_url)
    return f"{'https' if parts.scheme == 'wss' else 'http'}://{parts.netloc}/api/stats"


def tunnel_check(server: ServerProbe, port: int) -> Check:
    if not server.reachable:
        return Check(False, server.detail)
    addrs = {a for a in server.listening if a.rpartition(":")[2] == str(port)}
    if not addrs:
        return Check(False, f"sunucuda {port} dinlenmiyor: tünel kapalı")
    if addrs - {f"127.0.0.1:{port}", f"[::1]:{port}"}:
        return Check(False, f"sunucuda {port} 127.0.0.1 dışında da dinleniyor")
    return Check(True, f"sunucuda 127.0.0.1:{port} dinleniyor")


def peer_check(relay: RelayProbe, peer: str) -> Check:
    if not relay.reachable:
        return Check(False, "relay'e ulaşılamıyor")
    if peer in relay.peers:
        return Check(True, f"{peer} relay'e bağlı")
    return Check(False, f"{peer} relay'e bağlı değil")


def call_state(server: ServerProbe, dialing_here: bool) -> CallState:
    if dialing_here or (server.reachable and server.dialer):
        return "dialing"
    if not server.reachable:
        return "unknown"
    return "active" if server.channels > 0 else "idle"


def build_status(
    relay: RelayProbe, server: ServerProbe, *, dialing_here: bool, last: str
) -> dict[str, Any]:
    """The `GET /api/demo/status` body."""
    checks = {
        "relay": Check(True, f"açık, {len(relay.peers)} eş bağlı")
        if relay.reachable
        else Check(False, relay.detail),
        "gateway_a": peer_check(relay, "gw-a"),
        "gateway_b": peer_check(relay, "gw-b"),
        "tunnel_a": tunnel_check(server, PORT_A),
        "tunnel_b": tunnel_check(server, PORT_B),
        "pbx": Check(True, "asterisk çalışıyor")
        if server.reachable and server.pbx_up
        else Check(False, server.detail if not server.reachable else "asterisk cevap vermiyor"),
    }
    state = call_state(server, dialing_here)
    detail = {
        "dialing": "call.sh çalışıyor: telefon A aranıyor, A açınca B",
        "active": f"sunucuda {server.channels} kanal açık",
        "idle": last,
        "unknown": "sunucuya ulaşılamıyor",
    }[state]
    ready = state == "idle" and all(c.ok for c in checks.values())
    return {
        "ready": ready,
        "checks": {name: c.as_dict() for name, c in checks.items()},
        "call": {"state": state, "detail": detail},
    }


def admit(status: dict[str, Any], mode: CallMode = "pair") -> tuple[int, str]:
    """May a call start now? `(202, ...)` yes, `(409, ...)` one is up, `(503, ...)` not ready.
    A `direct` call bridges the phones in Asterisk, so it needs only the PBX check."""
    state = status["call"]["state"]
    if state in ("dialing", "active"):
        return 409, "arama sürüyor"
    checks = status["checks"].items()
    down = [n for n, c in checks if c["state"] != "ok" and (mode == "pair" or n == "pbx")]
    if down:
        return 503, "hazır değil: " + ", ".join(down)
    if state != "idle":
        return 503, "hazır değil: arama durumu bilinmiyor"
    return 202, "aranıyor"


def last_line(text: str) -> str:
    """The last non-empty line of call.sh's output, digit runs masked (it prints no numbers)."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return logsafe.mask_text(lines[-1])[:160] if lines else ""


# --- the server side: ssh, or a local stand-in -----------------------------------------------


class ServerOps(Protocol):
    async def probe(self) -> ServerProbe: ...

    async def pair(self, mode: CallMode = "pair") -> tuple[int, str]:
        """Run `call.sh <mode>` to the end: exit code and its last line."""
        ...

    async def hangup(self) -> str: ...


@dataclass(frozen=True)
class SshTarget:
    host: str
    user: str = "root"
    key: Path = Path("~/.ssh/kadem_server")

    @property
    def login(self) -> str:
        return f"{self.user}@{self.host}"

    def options(self, *, control: bool) -> list[str]:
        opts = ["-i", str(self.key.expanduser()), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes"]
        opts += ["-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5"]
        opts += ["-o", "ServerAliveCountMax=3"]
        if control and os.name != "nt":  # one shared connection for the status polls
            path = Path.home() / ".ssh" / "cm-kadem-%C"
            opts += ["-o", "ControlMaster=auto", "-o", f"ControlPath={path}"]
            opts += ["-o", "ControlPersist=60"]
        return opts

    def command(self, remote: str) -> list[str]:
        return ["ssh", *self.options(control=True), self.login, remote]

    def tunnel(self) -> list[str]:
        """docs/gateway.md 3: relay 8800 to the Mac, the Mac's AudioSocket 9092 to the server."""
        forward = ["-N", "-L", f"{RELAY_PORT}:127.0.0.1:{RELAY_PORT}"]
        forward += [
            "-R",
            f"127.0.0.1:{PORT_A}:127.0.0.1:{PORT_A}",
            "-o",
            "ExitOnForwardFailure=yes",
        ]
        return ["ssh", *self.options(control=False), *forward, self.login]


class SshOps:
    """The real server: every step is one ssh command; ssh's stderr is never read."""

    def __init__(self, target: SshTarget) -> None:
        self.target = target

    async def _run(self, remote: str, timeout: float) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(
            *self.target.command(remote),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except BaseException:  # timed out or cancelled (hangup): leave no ssh behind
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise
        return proc.returncode or 0, out.decode(errors="replace")

    async def probe(self) -> ServerProbe:
        try:
            code, out = await self._run(PROBE_CMD, PROBE_TIMEOUT_S)
        except TimeoutError:
            return ServerProbe(False, "sunucu cevap vermedi (zaman aşımı)")
        except OSError:
            return ServerProbe(False, "ssh çalıştırılamadı")
        if code == 255:
            return ServerProbe(False, "sunucuya ulaşılamadı (ssh)")
        return parse_probe(out)

    async def pair(self, mode: CallMode = "pair") -> tuple[int, str]:
        try:
            code, out = await self._run(f"{CALL_SH} {mode} 2>&1", PAIR_TIMEOUT_S)
        except TimeoutError:
            return 124, f"call.sh {PAIR_TIMEOUT_S:.0f} sn'de bitmedi"
        if code == 255:
            return code, "sunucuya ulaşılamadı (ssh)"
        return code, last_line(out)

    async def hangup(self) -> str:
        try:
            code, out = await self._run(HANGUP_CMD, HANGUP_TIMEOUT_S)
        except TimeoutError:
            return "kapatma komutu zaman aşımına uğradı"
        if code == 255:
            return "sunucuya ulaşılamadı (ssh)"
        return last_line(out) or "kapatma komutu cevap vermedi"


class FakeOps:
    """The server's stand-in for development: tunnels and PBX always up; `pair` dials the local
    gateways with fake phones, A on 9092, then B on 9093 a moment later, like call.sh."""

    def __init__(self, pcm: bytes, ports: tuple[int, int] = (PORT_A, PORT_B), gap_s: float = 1.0):
        self.pcm, self.ports, self.gap_s = pcm, ports, gap_s
        self.phones: set[asyncio.Task[bytes]] = set()

    async def probe(self) -> ServerProbe:
        live = [t for t in self.phones if not t.done()]
        listening = frozenset(f"127.0.0.1:{p}" for p in (PORT_A, PORT_B))
        return ServerProbe(True, "", listening, True, len(live), False)

    async def pair(self, mode: CallMode = "pair") -> tuple[int, str]:
        if mode == "direct":  # Asterisk would bridge the phones; there is nothing local to dial
            return 0, "sahte: doğrudan köprü (geçit yok)"
        self._dial(self.ports[0])
        await asyncio.sleep(self.gap_s)
        self._dial(self.ports[1])
        return 0, "sahte: telefon A ve B arandı"

    def _dial(self, port: int) -> None:
        from kadem.gateway.fakephone import dial_audiosocket

        task = asyncio.create_task(dial_audiosocket(self.pcm, port=port))
        self.phones.add(task)
        task.add_done_callback(self._ended)

    def _ended(self, task: asyncio.Task[bytes]) -> None:
        self.phones.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            log.warning("fake phone ended: %s", type(exc).__name__)

    async def hangup(self) -> str:
        phones = list(self.phones)
        for task in phones:
            task.cancel()
        await asyncio.gather(*phones, return_exceptions=True)
        return "sahte aramalar kapatıldı"


# --- the controller: cached status and the one-call lock -------------------------------------


def probe_relay(relay_url: str) -> RelayProbe:
    """Blocking: the relay's peers through the 8800 tunnel."""
    try:
        with urllib.request.urlopen(stats_url(relay_url), timeout=RELAY_TIMEOUT_S) as resp:
            return parse_stats(resp.read())
    except (urllib.error.URLError, OSError, ValueError):
        return RelayProbe(False, f"relay'e ulaşılamıyor ({RELAY_PORT} tüneli ve relay açık mı?)")


class DemoController:
    """Status for the page and the lock that makes one press one pair of calls."""

    def __init__(
        self,
        ops: ServerOps,
        relay: Callable[[], Awaitable[RelayProbe]],
        *,
        fake: bool = False,
        cache_s: float = STATUS_CACHE_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ops, self.relay, self.fake = ops, relay, fake
        self.cache_s, self.clock = cache_s, clock
        self.last = "arama yok"
        self._probes: tuple[RelayProbe, ServerProbe] = (
            RelayProbe(False, "henüz bakılmadı"),
            ServerProbe(False, "henüz bakılmadı"),
        )
        self._probed_at = -math.inf
        self._probe_lock = asyncio.Lock()
        self._call_lock = asyncio.Lock()
        self._dialer: asyncio.Task[None] | None = None

    @property
    def dialing(self) -> bool:
        return self._dialer is not None and not self._dialer.done()

    def _compose(self) -> dict[str, Any]:
        relay, server = self._probes
        status = build_status(relay, server, dialing_here=self.dialing, last=self.last)
        return {"t_ms": rc.epoch_ms(), "fake": self.fake, **status}

    async def status(self, *, fresh: bool = False) -> dict[str, Any]:
        async with self._probe_lock:
            if fresh or self.clock() - self._probed_at >= self.cache_s:
                relay, server = await asyncio.gather(self.relay(), self.ops.probe())
                self._probes, self._probed_at = (relay, server), self.clock()
        return self._compose()

    async def call(self, mode: CallMode = "pair") -> tuple[int, dict[str, Any]]:
        async with self._call_lock:
            if self.dialing:
                return 409, {"error": "arama sürüyor", "status": self._compose()}
            status = await self.status(fresh=True)
            code, reason = admit(status, mode)
            if code != 202:
                return code, {"error": reason, "status": status}
            self.last = "aranıyor"
            self._dialer = asyncio.create_task(self._pair(mode))
            log.info("demo: call.sh %s started", mode)
            return 202, {"started": True, "status": self._compose()}

    async def _pair(self, mode: CallMode) -> None:
        try:
            code, line = await self.ops.pair(mode)
        except asyncio.CancelledError:
            self.last = "arama kapatıldı"
            raise
        except Exception as exc:
            log.warning("demo: call.sh %s failed: %s", mode, type(exc).__name__)
            self.last = "call.sh çalıştırılamadı"
            return
        finally:
            self._probed_at = -math.inf  # the next status looks again
        self.last = line if code == 0 else f"call.sh hata ({code}): {line}"
        log.info("demo: call.sh %s exited %d", mode, code)

    async def hangup(self) -> dict[str, Any]:
        if self._dialer is not None and self.dialing:
            self._dialer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._dialer
        try:
            self.last = await self.ops.hangup()
        except Exception as exc:
            log.warning("demo: hangup failed: %s", type(exc).__name__)
            self.last = "kapatma komutu çalıştırılamadı"
        log.info("demo: hangup")
        return await self.status(fresh=True)


# --- HTTP ------------------------------------------------------------------------------------


def _hostname(host_header: str) -> str:
    return (urlsplit(f"//{host_header}").hostname or "").lower()


def create_app(controller: DemoController) -> FastAPI:
    app = FastAPI(title="Kadem demo control")
    app.state.controller = controller

    @app.middleware("http")
    async def local_only(request: Request, call_next: Callable[[Request], Awaitable[Response]]):
        # The port is on 127.0.0.1 only; this also stops DNS rebinding and a foreign page's
        # plain form POST (which CORS alone would not block) from dialling real phones.
        if _hostname(request.headers.get("host", "")) not in LOCAL_HOSTS:
            return JSONResponse({"error": "yalnız 127.0.0.1 / localhost"}, status_code=403)
        origin = request.headers.get("origin")
        if request.method == "POST" and origin and not re.fullmatch(LOCAL_ORIGIN, origin):
            return JSONResponse({"error": "bu köken arama başlatamaz"}, status_code=403)
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=LOCAL_ORIGIN,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )

    @app.get("/api/demo/status")
    async def get_status() -> dict[str, Any]:
        return await controller.status()

    @app.post("/api/demo/call")
    async def post_call(mode: CallMode = "pair") -> JSONResponse:
        code, body = await controller.call(mode)
        return JSONResponse(body, status_code=code)

    @app.post("/api/demo/hangup")
    async def post_hangup() -> dict[str, Any]:
        return await controller.hangup()

    return app


# --- settings --------------------------------------------------------------------------------


def read_env_file(path: Path, keys: set[str]) -> dict[str, str]:
    """Only `keys` from a `KEY=value` file; a missing file is empty."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        if key in keys:
            values[key] = value.strip().strip("'\"")
    return values


def setting(name: str, env_file: Path = Path(".env")) -> str | None:
    return os.environ.get(name) or read_env_file(env_file, {name}).get(name) or None


def ssh_target() -> SshTarget:
    host = setting("KADEM_SERVER_HOST")
    if not host:
        raise SystemExit("KADEM_SERVER_HOST yok: ortama ya da çalışma dizinindeki .env'e yazın")
    user = setting("KADEM_SERVER_SSH_USER") or "root"
    key = setting("KADEM_SERVER_SSH_KEY") or "~/.ssh/kadem_server"
    return SshTarget(host, user, Path(key))


def demo_port() -> int:
    return int(os.environ.get("KADEM_DEMO_PORT", str(DEFAULT_PORT)))


def make_controller(args: argparse.Namespace) -> DemoController:
    url = rc.relay_url()

    async def relay() -> RelayProbe:
        return await asyncio.to_thread(probe_relay, url)

    if args.fake:
        pcm = bytes(round(FAKE_TALK_S * 8000) * 2)
        if args.fake_wav:
            from kadem.gateway.fakephone import read_wav_8k

            pcm = read_wav_8k(Path(args.fake_wav))
        return DemoController(FakeOps(pcm), relay, fake=True)
    return DemoController(SshOps(ssh_target()), relay)


def format_status(status: dict[str, Any]) -> str:
    rows = [(name, c["state"], c["detail"]) for name, c in status["checks"].items()]
    rows.append(("arama", status["call"]["state"], status["call"]["detail"]))
    lines = [f"{name:<10} {state:<8} {detail}" for name, state, detail in rows]
    lines.append(f"hazır: {'evet' if status['ready'] else 'hayır'}" + (" (sahte)" * status["fake"]))
    return "\n".join(lines)


# --- prepare / stop --------------------------------------------------------------------------


@dataclass(frozen=True)
class ProcSpec:
    name: str
    argv: list[str]
    marker: str  # a piece of its command line, so a reused pid is never taken for it
    env: dict[str, str] = field(default_factory=dict)
    stop_signal: int = signal.SIGINT  # Python processes shut down cleanly on SIGINT


def proc_specs(args: argparse.Namespace, py: str = sys.executable) -> list[ProcSpec]:
    """What `prepare` runs: tunnel, gateway A, control; with --fake relay, A, B, control."""
    control = [py, "-m", "kadem.gateway.demo", "serve", "--port", str(args.port)]
    gateway = [py, "-m", "kadem.gateway", "--peer-to"]
    marker = "kadem.gateway.demo serve"
    if not args.fake:
        return [
            ProcSpec(
                "tunnel", ssh_target().tunnel(), "ExitOnForwardFailure=yes", {}, signal.SIGTERM
            ),
            ProcSpec(
                "gateway-a",
                [*gateway, "b", "--name", "a"],
                "--peer-to b --name a",
                {"KADEM_GATEWAY_AUDIO_PORT": str(PORT_A)},
            ),
            ProcSpec("control", control, marker),
        ]
    fake = ["--fake"]
    if args.fake_wav:
        fake += ["--fake-wav", str(Path(args.fake_wav).resolve())]
    return [
        ProcSpec(
            "relay", [py, "-m", "kadem.relay"], "-m kadem.relay", {"KADEM_RELAY_HOST": "127.0.0.1"}
        ),
        ProcSpec(
            "gateway-a",
            [*gateway, "b", "--name", "a", "--no-warm"],
            "--peer-to b --name a",
            {"KADEM_GATEWAY_AUDIO_PORT": str(PORT_A)},
        ),
        ProcSpec(
            "gateway-b",
            [*gateway, "a", "--name", "b", "--no-warm"],
            "--peer-to a --name b",
            {"KADEM_GATEWAY_AUDIO_PORT": str(PORT_B)},
        ),
        ProcSpec("control", [*control, *fake], marker),
    ]


def own_checks(fake: bool) -> list[str]:
    """The checks `prepare` waits for: what it started (gateway B is Salih's, unless --fake)."""
    return ["relay", "gateway_a", "gateway_b"] if fake else ["relay", "tunnel_a", "gateway_a"]


def _posix_only() -> None:
    if os.name == "nt":
        raise SystemExit("prepare/stop yalnız macOS ve Linux'ta (geçit A Mac'te koşar)")


def load_state() -> dict[str, Any]:
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def save_state(state: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def alive(pid: int, marker: str) -> bool:
    """Is `pid` running and still the process we started (`marker` in its command line)?"""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    ps = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True)
    return marker in ps.stdout


def start(spec: ProcSpec) -> subprocess.Popen[bytes]:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with (STATE_DIR / f"{spec.name}.log").open("ab") as out:
        return subprocess.Popen(
            spec.argv,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            env={**os.environ, **spec.env},
            start_new_session=True,  # outlives `prepare`; Ctrl-C here does not reach it
        )


def prepare(args: argparse.Namespace) -> int:
    _posix_only()
    state = load_state()
    procs: dict[str, Any] = state.get("procs", {})
    if (
        procs
        and state.get("fake") != args.fake
        and any(alive(p["pid"], p["marker"]) for p in procs.values())
    ):
        print("öbür kipte süreçler çalışıyor; önce: python -m kadem.gateway.demo stop")
        return 1
    state = {"fake": args.fake, "procs": procs}
    started: dict[str, subprocess.Popen[bytes]] = {}
    for spec in proc_specs(args):
        entry = procs.get(spec.name)
        if entry and alive(entry["pid"], entry["marker"]):
            print(f"{spec.name:<10} zaten çalışıyor (pid {entry['pid']})")
            continue
        proc = start(spec)
        started[spec.name] = proc
        procs[spec.name] = {"pid": proc.pid, "marker": spec.marker, "signal": spec.stop_signal}
        save_state(state)
        print(f"{spec.name:<10} başlatıldı (pid {proc.pid}, log {STATE_DIR / spec.name}.log)")
    return asyncio.run(_wait_ready(args, started))


async def _wait_ready(args: argparse.Namespace, started: dict[str, subprocess.Popen[bytes]]) -> int:
    controller = make_controller(args)
    wanted = own_checks(args.fake)
    deadline = time.monotonic() + args.wait
    print(
        f"bekleniyor: {', '.join(wanted)}, kontrol 127.0.0.1:{args.port}"
        f" (en çok {args.wait:.0f} sn)"
    )
    while True:
        for name, proc in started.items():
            if (code := proc.poll()) is not None:
                print(f"{name} kapandı (çıkış {code}); ayrıntı: {STATE_DIR / name}.log")
                return 1
        status = await controller.status(fresh=True)
        ok = all(status["checks"][name]["state"] == "ok" for name in wanted)
        if ok and await _port_open(args.port):
            print(format_status(status))
            return 0
        if time.monotonic() > deadline:
            print(format_status(status))
            print("zaman aşımı: hazır olmayanlar yukarıda; loglar " + str(STATE_DIR))
            return 1
        await asyncio.sleep(1.0)


async def _port_open(port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 1.0)
    except (OSError, TimeoutError):
        return False
    writer.close()
    return True


def stop(_args: argparse.Namespace) -> int:
    _posix_only()
    procs: dict[str, Any] = load_state().get("procs", {})
    if not procs:
        print("durdurulacak süreç yok")
        return 0
    for name, entry in reversed(list(procs.items())):
        pid, marker = entry["pid"], entry["marker"]
        if not alive(pid, marker):
            print(f"{name:<10} zaten kapalı")
            continue
        os.kill(pid, entry.get("signal", signal.SIGTERM))
        deadline = time.monotonic() + 8.0
        while alive(pid, marker) and time.monotonic() < deadline:
            time.sleep(0.2)
        if alive(pid, marker):
            os.kill(pid, signal.SIGKILL)
        print(f"{name:<10} durduruldu")
    STATE_FILE.unlink(missing_ok=True)
    return 0


# --- CLI -------------------------------------------------------------------------------------


def serve(args: argparse.Namespace) -> int:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logsafe.install()
    app = create_app(make_controller(args))
    uvicorn.run(app, host="127.0.0.1", port=args.port)  # never on another interface
    return 0


def show_status(args: argparse.Namespace) -> int:
    status = asyncio.run(make_controller(args).status(fresh=True))
    print(format_status(status))
    return 0 if status["ready"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m kadem.gateway.demo",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "command", nargs="?", default="serve", choices=("serve", "status", "prepare", "stop")
    )
    parser.add_argument("--port", type=int, default=demo_port(), help="control port (8700)")
    parser.add_argument("--fake", action="store_true", help="local stand-in for the server")
    parser.add_argument("--fake-wav", help="--fake: what the fake phones say (default: silence)")
    parser.add_argument("--wait", type=float, default=READY_TIMEOUT_S, help="prepare: seconds")
    args = parser.parse_args(argv)
    commands = {"serve": serve, "status": show_status, "prepare": prepare, "stop": stop}
    with fine_timer():  # the fake phones pace 20 ms frames too
        return commands[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
