import argparse
import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kadem.gateway import demo
from kadem.gateway.demo import (
    DemoController,
    RelayProbe,
    ServerProbe,
    admit,
    build_status,
    parse_probe,
    parse_stats,
)

PROBE_OK = """listen 127.0.0.1:9092
listen 127.0.0.1:9093
pbx up
channels 0
dialer 0
"""
RELAY_OK = RelayProbe(True, "", frozenset({"gw-a", "gw-b"}))
SERVER_OK = parse_probe(PROBE_OK)


def status(relay: RelayProbe = RELAY_OK, server: ServerProbe = SERVER_OK, dialing: bool = False):
    return build_status(relay, server, dialing_here=dialing, last="arama yok")


# --- parsing ---------------------------------------------------------------------------------


def test_parse_probe_reads_listeners_pbx_channels_and_dialer() -> None:
    probe = parse_probe(
        PROBE_OK.replace("channels 0", "channels 3").replace("dialer 0", "dialer 1")
    )
    assert probe.reachable
    assert probe.listening == {"127.0.0.1:9092", "127.0.0.1:9093"}
    assert probe.pbx_up and probe.channels == 3 and probe.dialer


def test_parse_probe_cut_off_answer_is_unreachable() -> None:
    assert not parse_probe("listen 127.0.0.1:9092\npbx up\n").reachable
    assert not parse_probe("pbx up\nchannels x\ndialer 0\n").reachable


def test_parse_stats_peers_and_bad_bodies() -> None:
    assert parse_stats(b'{"t_ms": 1, "links": {}, "peers": {"gw-a": {}}}').peers == {"gw-a"}
    assert not parse_stats(b"not json").reachable
    assert not parse_stats(b'{"links": {}}').reachable


def test_stats_url_from_relay_url() -> None:
    assert demo.stats_url("ws://127.0.0.1:8800") == "http://127.0.0.1:8800/api/stats"
    assert demo.stats_url("ws://127.0.0.1:8800/ws/peer") == "http://127.0.0.1:8800/api/stats"
    assert (
        demo.stats_url("wss://relay.example:443/ws/peer") == "https://relay.example:443/api/stats"
    )


def test_last_line_masks_digit_runs() -> None:
    assert demo.last_line("aranıyor: telefon A\n\n") == "aranıyor: telefon A"
    assert "5321112253" not in demo.last_line("hata 05321112253\n")
    assert demo.last_line("") == ""


def test_read_env_file_reads_only_asked_keys(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("# comment\nKADEM_SERVER_HOST='h.example'\nSECRET=x\nexport KADEM_X=1\n")
    assert demo.read_env_file(env, {"KADEM_SERVER_HOST", "KADEM_X"}) == {
        "KADEM_SERVER_HOST": "h.example",
        "KADEM_X": "1",
    }
    assert demo.read_env_file(tmp_path / "missing", {"A"}) == {}


# --- status and admission --------------------------------------------------------------------


def test_everything_up_and_idle_is_ready() -> None:
    st = status()
    assert st["ready"]
    assert all(c["state"] == "ok" for c in st["checks"].values())
    assert st["call"] == {"state": "idle", "detail": "arama yok"}
    assert admit(st) == (202, "aranıyor")


def test_missing_gateway_b_is_not_ready() -> None:
    st = status(relay=RelayProbe(True, "", frozenset({"gw-a"})))
    assert st["checks"]["gateway_b"]["state"] == "down"
    assert not st["ready"]
    assert admit(st) == (503, "hazır değil: gateway_b")


def test_relay_down_takes_both_gateways_down() -> None:
    st = status(relay=RelayProbe(False, "relay'e ulaşılamıyor"))
    assert [n for n, c in st["checks"].items() if c["state"] == "down"] == [
        "relay",
        "gateway_a",
        "gateway_b",
    ]


def test_closed_or_wide_tunnel_is_down() -> None:
    closed = status(server=parse_probe(PROBE_OK.replace("listen 127.0.0.1:9093\n", "")))
    assert closed["checks"]["tunnel_b"]["state"] == "down"
    assert "tünel kapalı" in closed["checks"]["tunnel_b"]["detail"]
    wide = status(server=parse_probe(PROBE_OK + "listen 0.0.0.0:9092\n"))
    assert wide["checks"]["tunnel_a"]["state"] == "down"


def test_unreachable_server_downs_tunnels_and_pbx_and_call_is_unknown() -> None:
    st = status(server=ServerProbe(False, "sunucuya ulaşılamadı (ssh)"))
    for name in ("tunnel_a", "tunnel_b", "pbx"):
        assert st["checks"][name] == {"state": "down", "detail": "sunucuya ulaşılamadı (ssh)"}
    assert st["call"]["state"] == "unknown"
    assert admit(st)[0] == 503


def test_open_channels_or_running_call_sh_block_a_second_call() -> None:
    active = status(server=parse_probe(PROBE_OK.replace("channels 0", "channels 2")))
    assert active["call"]["state"] == "active"
    assert admit(active) == (409, "arama sürüyor")
    dialing = status(server=parse_probe(PROBE_OK.replace("dialer 0", "dialer 1")))
    assert dialing["call"]["state"] == "dialing"
    assert admit(dialing)[0] == 409
    assert admit(status(dialing=True))[0] == 409


def test_direct_call_needs_only_the_pbx() -> None:
    no_kadem = status(
        relay=RelayProbe(False, "relay'e ulaşılamıyor"),
        server=parse_probe("pbx up\nchannels 0\ndialer 0\n"),
    )
    assert not no_kadem["ready"]
    assert admit(no_kadem)[0] == 503
    assert admit(no_kadem, "direct") == (202, "aranıyor")
    pbx_down = status(server=parse_probe(PROBE_OK.replace("pbx up", "pbx down")))
    assert admit(pbx_down, "direct") == (503, "hazır değil: pbx")
    active = status(server=parse_probe(PROBE_OK.replace("channels 0", "channels 2")))
    assert admit(active, "direct") == (409, "arama sürüyor")
    unknown = status(server=ServerProbe(False, "sunucuya ulaşılamadı (ssh)"))
    assert admit(unknown, "direct")[0] == 503


# --- controller ------------------------------------------------------------------------------


class StubOps:
    """call.sh that keeps ringing until cancelled (or returns at once with `quick`)."""

    def __init__(self, quick: bool = False) -> None:
        self.server = SERVER_OK
        self.probes = self.pairs = self.hangups = 0
        self.quick = quick
        self.modes: list[demo.CallMode] = []

    async def probe(self) -> ServerProbe:
        self.probes += 1
        return self.server

    async def pair(self, mode: demo.CallMode = "pair") -> tuple[int, str]:
        self.pairs += 1
        self.modes.append(mode)
        if not self.quick:
            await asyncio.sleep(3600)
        return 0, "aranıyor: telefon B (çift)"

    async def hangup(self) -> str:
        self.hangups += 1
        return "sunucuda aramalar kapatıldı"


async def relay_ok() -> RelayProbe:
    return RELAY_OK


async def test_status_is_cached_within_cache_window() -> None:
    now = [0.0]
    ops = StubOps()
    ctl = DemoController(ops, relay_ok, cache_s=1.0, clock=lambda: now[0])
    await ctl.status()
    await ctl.status()
    assert ops.probes == 1
    now[0] = 1.5
    await ctl.status()
    assert ops.probes == 2


async def test_second_call_while_dialing_is_refused_and_hangup_cancels() -> None:
    ops = StubOps()
    ctl = DemoController(ops, relay_ok)
    code, body = await ctl.call()
    assert code == 202 and body["status"]["call"]["state"] == "dialing"
    code, body = await ctl.call()
    assert code == 409 and body["error"] == "arama sürüyor"
    await asyncio.sleep(0)
    assert ops.pairs == 1
    after = await ctl.hangup()
    assert ops.hangups == 1
    assert after["call"] == {"state": "idle", "detail": "sunucuda aramalar kapatıldı"}
    assert (await ctl.call())[0] == 202


async def test_call_up_on_the_server_refuses_until_it_ends() -> None:
    ops = StubOps(quick=True)
    ctl = DemoController(ops, relay_ok)
    assert (await ctl.call())[0] == 202
    await asyncio.sleep(0)  # call.sh returns; both phones are on the line
    ops.server = parse_probe(PROBE_OK.replace("channels 0", "channels 2"))
    assert (await ctl.call())[0] == 409
    ops.server = SERVER_OK
    st = await ctl.status(fresh=True)
    assert st["call"] == {"state": "idle", "detail": "aranıyor: telefon B (çift)"}


async def test_call_when_not_ready_is_503_and_runs_nothing() -> None:
    async def relay_a_only() -> RelayProbe:
        return RelayProbe(True, "", frozenset({"gw-a"}))

    ops = StubOps()
    code, body = await DemoController(ops, relay_a_only).call()
    assert code == 503 and "gateway_b" in body["error"]
    assert ops.pairs == 0


async def test_fake_ops_dials_both_local_gateways_and_hangs_up() -> None:
    seen: list[int] = []

    async def gateway(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        seen.append(writer.get_extra_info("sockname")[1])
        with pytest.raises(Exception):  # noqa: B017 - either side may end it
            while await reader.read(4096):
                pass
            raise ConnectionError
        writer.close()

    servers = [await asyncio.start_server(gateway, "127.0.0.1", 0) for _ in range(2)]
    ports = tuple(s.sockets[0].getsockname()[1] for s in servers)
    ops = demo.FakeOps(bytes(16000), ports=(ports[0], ports[1]), gap_s=0.01)
    assert await ops.pair() == (0, "sahte: telefon A ve B arandı")
    await asyncio.sleep(0.1)
    assert (await ops.probe()).channels == 2
    assert sorted(seen) == sorted(ports)
    await ops.hangup()
    assert (await ops.probe()).channels == 0
    for s in servers:
        s.close()


async def test_simultaneous_presses_start_exactly_one_call() -> None:
    ops = StubOps()
    ctl = DemoController(ops, relay_ok)
    results = await asyncio.gather(*(ctl.call() for _ in range(5)))
    assert sorted(code for code, _ in results) == [202, 409, 409, 409, 409]
    await asyncio.sleep(0)
    assert ops.pairs == 1
    await ctl.hangup()


class FailingOps(StubOps):
    def __init__(self, outcome: Exception | tuple[int, str]) -> None:
        super().__init__()
        self.outcome = outcome

    async def pair(self, mode: demo.CallMode = "pair") -> tuple[int, str]:
        self.pairs += 1
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


@pytest.mark.parametrize(
    ("outcome", "detail"),
    [
        (
            (1, "telefon A 45 sn içinde açılmadı"),
            "call.sh hata (1): telefon A 45 sn içinde açılmadı",
        ),
        (OSError("ssh"), "call.sh çalıştırılamadı"),
    ],
)
async def test_failed_call_sh_reports_and_frees_the_button(
    outcome: Exception | tuple[int, str], detail: str
) -> None:
    ops = FailingOps(outcome)
    ctl = DemoController(ops, relay_ok)
    assert (await ctl.call())[0] == 202
    assert ctl._dialer is not None
    await ctl._dialer
    st = await ctl.status()
    assert st["call"] == {"state": "idle", "detail": detail} and st["ready"]
    assert (await ctl.call())[0] == 202
    assert ctl._dialer is not None
    await ctl._dialer
    assert ops.pairs == 2


async def test_ssh_failure_reads_no_stderr_and_names_no_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = "198.51.100.7"
    script = f"import sys; sys.stderr.write('ssh: connect to host {host}: refused'); sys.exit(255)"
    target = demo.SshTarget(host)
    monkeypatch.setattr(
        demo.SshTarget, "command", lambda self, remote: [demo.sys.executable, "-c", script]
    )
    ops = demo.SshOps(target)
    probe = await ops.probe()
    assert not probe.reachable and host not in probe.detail
    code, line = await ops.pair()
    assert code == 255 and host not in line
    assert host not in await ops.hangup()
    st = build_status(RELAY_OK, probe, dialing_here=False, last="arama yok")
    assert host not in str(st) and admit(st)[0] == 503


# --- HTTP ------------------------------------------------------------------------------------


@pytest.fixture
def client() -> Iterator[tuple[TestClient, StubOps]]:
    ops = StubOps()
    app = demo.create_app(DemoController(ops, relay_ok))
    with TestClient(app, base_url="http://127.0.0.1:8700") as c:
        yield c, ops


def test_http_status_call_twice_and_hangup(client: tuple[TestClient, StubOps]) -> None:
    c, ops = client
    st = c.get("/api/demo/status").json()
    assert st["ready"] and set(st["checks"]) == {
        "relay",
        "gateway_a",
        "gateway_b",
        "tunnel_a",
        "tunnel_b",
        "pbx",
    }
    assert c.post("/api/demo/call").status_code == 202
    second = c.post("/api/demo/call")
    assert second.status_code == 409
    assert second.json()["status"]["call"]["state"] == "dialing"
    assert ops.pairs == 1
    assert c.post("/api/demo/hangup").json()["call"]["state"] == "idle"


def test_http_direct_call_runs_call_sh_direct_without_gateways() -> None:
    async def relay_down() -> RelayProbe:
        return RelayProbe(False, "relay'e ulaşılamıyor")

    ops = StubOps(quick=True)
    app = demo.create_app(DemoController(ops, relay_down))
    with TestClient(app, base_url="http://127.0.0.1:8700") as c:
        assert c.post("/api/demo/call").status_code == 503
        assert c.post("/api/demo/call", params={"mode": "nope"}).status_code == 422
        assert ops.modes == []
        assert c.post("/api/demo/call", params={"mode": "direct"}).status_code == 202
    assert ops.modes == ["direct"]


async def test_fake_direct_call_dials_no_gateway() -> None:
    ops = demo.FakeOps(b"", ports=(1, 2))
    assert await ops.pair("direct") == (0, "sahte: doğrudan köprü (geçit yok)")
    assert not ops.phones


def test_http_foreign_host_is_refused(client: tuple[TestClient, StubOps]) -> None:
    c, _ = client
    assert c.get("/api/demo/status", headers={"host": "evil.example:8700"}).status_code == 403
    assert c.get("/api/demo/status", headers={"host": "localhost:8700"}).status_code == 200


def test_http_post_from_foreign_origin_is_refused(client: tuple[TestClient, StubOps]) -> None:
    c, ops = client
    r = c.post("/api/demo/call", headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    assert c.post("/api/demo/call", headers={"origin": "null"}).status_code == 403
    assert ops.pairs == 0
    assert c.post("/api/demo/call", headers={"origin": "http://127.0.0.1:8800"}).status_code == 202


def test_http_cors_only_for_local_origins(client: tuple[TestClient, StubOps]) -> None:
    c, _ = client
    for origin in ("http://127.0.0.1:8800", "http://localhost:5500", "http://localhost"):
        r = c.get("/api/demo/status", headers={"origin": origin})
        assert r.headers.get("access-control-allow-origin") == origin
        pre = c.options(
            "/api/demo/call",
            headers={"origin": origin, "access-control-request-method": "POST"},
        )
        assert pre.status_code == 200
    for origin in ("https://evil.example", "http://127.0.0.1.evil.example", "null"):
        r = c.get("/api/demo/status", headers={"origin": origin})
        assert "access-control-allow-origin" not in r.headers
        pre = c.options(
            "/api/demo/call",
            headers={"origin": origin, "access-control-request-method": "POST"},
        )
        assert pre.status_code == 400


# --- processes and ssh -----------------------------------------------------------------------


def args(**kw: object) -> argparse.Namespace:
    return argparse.Namespace(**{"fake": False, "fake_wav": None, "port": 8700, **kw})


def test_proc_specs_real_mode_tunnel_gateway_a_control(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KADEM_SERVER_HOST", "server.example")
    specs = {s.name: s for s in demo.proc_specs(args(), py="py")}
    assert list(specs) == ["tunnel", "gateway-a", "control"]
    tunnel = specs["tunnel"].argv
    assert tunnel[0] == "ssh" and tunnel[-1] == "root@server.example"
    assert "-N" in tunnel and "8800:127.0.0.1:8800" in tunnel
    assert "127.0.0.1:9092:127.0.0.1:9092" in tunnel
    assert not any("ControlMaster" in a for a in tunnel)  # the tunnel is its own connection
    assert specs["gateway-a"].env == {"KADEM_GATEWAY_AUDIO_PORT": "9092"}
    assert specs["control"].argv[-3:] == ["serve", "--port", "8700"]
    assert specs["control"].marker in " ".join(specs["control"].argv)
    assert all(s.marker in " ".join(s.argv) for s in specs.values())


def test_proc_specs_fake_mode_relay_both_gateways_control() -> None:
    specs = {s.name: s for s in demo.proc_specs(args(fake=True), py="py")}
    assert list(specs) == ["relay", "gateway-a", "gateway-b", "control"]
    assert specs["relay"].env == {"KADEM_RELAY_HOST": "127.0.0.1"}
    assert specs["gateway-b"].env == {"KADEM_GATEWAY_AUDIO_PORT": "9093"}
    assert "--fake" in specs["control"].argv
    assert all(s.marker in " ".join(s.argv) for s in specs.values())


def test_missing_server_host_says_where_to_put_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("KADEM_SERVER_HOST", raising=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="KADEM_SERVER_HOST"):
        demo.ssh_target()


def test_ssh_command_is_batch_mode_with_the_kadem_key() -> None:
    cmd = demo.SshTarget("server.example").command("true")
    assert cmd[0] == "ssh" and cmd[-2:] == ["root@server.example", "true"]
    assert "BatchMode=yes" in cmd and "IdentitiesOnly=yes" in cmd
    assert cmd[cmd.index("-i") + 1].endswith("kadem_server")
