"""scripts/stage_link.py: schedule parsing, ordering and PUT calls against a fake HTTP server."""

import importlib.util
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest


def _load() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "scripts" / "stage_link.py"
    spec = importlib.util.spec_from_file_location("stage_link", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sl = _load()


def test_default_schedule_is_the_stage_ladder():
    steps = sl.parse_steps(sl.DEFAULT_STEPS)
    assert [s.link_kbps for s in steps] == [64, 10, 4, 0.6, 4, 64]
    assert [s.duration_s for s in steps] == [20, 20, 20, 20, 20, 40]
    # every step resets loss and latency so a rehearsal leftover cannot stick (issue #119)
    assert all(s.loss_pct == 0 and s.latency_ms == 20 for s in steps)
    assert all(set(s.body()) == {"link_kbps", "loss_pct", "latency_ms"} for s in steps)


def test_parse_steps_optional_fields():
    steps = sl.parse_steps("10:64, 5:0.6:2:, 7:3::120")
    assert steps[0] == sl.Step(10, 64)
    assert steps[1] == sl.Step(5, 0.6, 2.0, None)
    assert steps[2] == sl.Step(7, 3, None, 120)


@pytest.mark.parametrize(
    "spec",
    ["", "10", "10:0", "-1:64", "1:64:101", "1:2:3:4:5", "x:64", "nan:64", "1:inf", "1:3:nan"],
)
def test_parse_steps_rejects_bad_input(spec: str):
    with pytest.raises(ValueError):
        sl.parse_steps(spec)


def test_steps_from_json_accepts_both_duration_keys():
    steps = sl.steps_from_json(
        [
            {"süre_s": 20, "link_kbps": 64},
            {"sure_s": 15, "link_kbps": 0.6, "loss": 5, "latency_ms": 200},
        ]
    )
    assert steps == [sl.Step(20, 64), sl.Step(15, 0.6, 5.0, 200)]


@pytest.mark.parametrize(
    "data",
    [
        [],
        {},
        [1],
        [{"link_kbps": 3}],
        [{"süre_s": 3}],
        [{"süre_s": 3, "link_kbps": None}],
        [{"süre_s": 3, "link_kbps": [3]}],
        [{"süre_s": 3, "link_kbps": 3, "latency_ms": {}}],
    ],
)
def test_steps_from_json_rejects_bad_input(data: Any):
    with pytest.raises(ValueError):
        sl.steps_from_json(data)


def test_timeline_keeps_order_and_accumulates_start():
    steps = sl.parse_steps("20:64,10:3,5:0.6")
    assert [(t, s.link_kbps) for t, s in sl.timeline(steps)] == [(0, 64), (20, 3), (30, 0.6)]


def test_body_uses_contract_field_names():
    assert sl.Step(1, 3).body() == {"link_kbps": 3}
    assert sl.Step(1, 3, 2.5, 90).body() == {"link_kbps": 3, "loss_pct": 2.5, "latency_ms": 90}


@pytest.mark.parametrize(
    ("url", "base"),
    [
        ("ws://127.0.0.1:8800", "http://127.0.0.1:8800"),
        ("ws://relay.local:8800/ws/peer", "http://relay.local:8800"),
        ("wss://relay.example/", "https://relay.example"),
        ("http://h:1/", "http://h:1"),
    ],
)
def test_http_base(url: str, base: str):
    assert sl.http_base(url) == base


@pytest.fixture
def fake_relay() -> Iterator[tuple[str, list[tuple[str, dict[str, Any]]]]]:
    calls: list[tuple[str, dict[str, Any]]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_PUT(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body))
            out = json.dumps({"link_kbps": body["link_kbps"], "latency_ms": 80}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", calls
    finally:
        server.shutdown()
        server.server_close()


def test_apply_step_puts_every_link(fake_relay: tuple[str, list[tuple[str, dict[str, Any]]]]):
    base, calls = fake_relay
    result = sl.apply_step(base, ["a-b", "b-a"], sl.Step(20, 0.6, 3.0))
    assert calls == [
        ("/api/links/a-b", {"link_kbps": 0.6, "loss_pct": 3.0}),
        ("/api/links/b-a", {"link_kbps": 0.6, "loss_pct": 3.0}),
    ]
    assert result["a-b"]["link_kbps"] == 0.6


def test_run_walks_the_schedule_in_order(
    fake_relay: tuple[str, list[tuple[str, dict[str, Any]]]], capsys: pytest.CaptureFixture[str]
):
    base, calls = fake_relay
    sl.run(sl.parse_steps("0:64,0:3,0:0.6,0:3,0:64"), ["main"], base)
    assert [body["link_kbps"] for _, body in calls] == [64, 3, 0.6, 3, 64]
    assert all(path == "/api/links/main" for path, _ in calls)
    assert "[5/5]" in capsys.readouterr().out


def test_dry_run_sends_nothing(
    fake_relay: tuple[str, list[tuple[str, dict[str, Any]]]], capsys: pytest.CaptureFixture[str]
):
    base, calls = fake_relay
    assert sl.main(["--dry-run", "--relay", base, "--steps", "20:64,20:3"]) == 0
    assert calls == []
    out = capsys.readouterr().out
    assert f"PUT {base}/api/links/a-b" in out and f"PUT {base}/api/links/b-a" in out


def test_wait_step_enter_skips_and_closed_stdin_falls_back_to_duration():
    import queue
    import time

    keys: queue.Queue[bool] = queue.Queue()
    keys.put(True)
    start = time.monotonic()
    sl.wait_step(keys, 5.0, manual=True)  # buffered Enter: returns at once
    assert time.monotonic() - start < 0.5
    keys.put(False)
    start = time.monotonic()
    sl.wait_step(keys, 0.2, manual=True)  # stdin closed: waits the step duration, never forever
    assert 0.15 < time.monotonic() - start < 1.0
    assert keys.get_nowait() is False  # the closed mark stays for the next step


def test_apply_step_retries_a_failing_put_then_succeeds():
    tries: list[str] = []

    def put(base: str, name: str, body: dict[str, Any]) -> dict[str, Any]:
        tries.append(name)
        if len(tries) < 3:
            raise OSError("tunnel hiccup")
        return body

    result = sl.apply_step("http://x", ["a-b"], sl.Step(20, 10), put, retry_wait_s=0)
    assert tries == ["a-b"] * 3
    assert result == {"a-b": {"link_kbps": 10}}


def test_apply_step_warns_and_still_sets_the_other_links(capsys: pytest.CaptureFixture[str]):
    tries: list[str] = []

    def put(base: str, name: str, body: dict[str, Any]) -> dict[str, Any]:
        tries.append(name)
        if name == "a-b":
            raise OSError("connection reset")
        return body

    result = sl.apply_step("http://x", ["a-b", "b-a"], sl.Step(20, 10), put, retry_wait_s=0)
    assert tries == ["a-b", "a-b", "a-b", "b-a"]
    assert result == {"b-a": {"link_kbps": 10}}
    err = capsys.readouterr().err
    assert "WARNING: a-b" in err and "3 tries" in err and "connection reset" in err


@pytest.fixture
def flaky_relay() -> Iterator[tuple[str, list[tuple[str, dict[str, Any]]]]]:
    """Like `fake_relay`, but every PUT on `b-a` gets a 500."""
    calls: list[tuple[str, dict[str, Any]]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_PUT(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body))
            if self.path.endswith("/b-a"):
                self.send_error(500)
                return
            out = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", calls
    finally:
        server.shutdown()
        server.server_close()


def test_run_goes_on_when_a_link_keeps_failing(
    flaky_relay: tuple[str, list[tuple[str, dict[str, Any]]]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    import queue

    monkeypatch.setattr(sl, "_enter_listener", lambda: queue.Queue())
    base, calls = flaky_relay
    sl.run(sl.parse_steps("0:64,0:10,0:64"), ["a-b", "b-a"], base)
    a_b = [body["link_kbps"] for path, body in calls if path.endswith("/a-b")]
    b_a = [body["link_kbps"] for path, body in calls if path.endswith("/b-a")]
    assert a_b == [64, 10, 64]  # the schedule never stopped
    assert b_a == [64] * 3 + [10] * 3 + [64] * 3  # 3 tries per step
    out = capsys.readouterr()
    assert "[3/3]" in out.out
    assert out.err.count("WARNING: step 2/3 b-a") == 1
    assert out.err.count(" b-a not set") == 3


def test_run_keeps_the_timeline_when_puts_are_slow(monkeypatch: pytest.MonkeyPatch):
    import time

    def slow_apply(*args: Any, **kwargs: Any) -> dict[str, dict[str, Any]]:
        time.sleep(0.25)
        return {}

    import queue

    monkeypatch.setattr(sl, "apply_step", slow_apply)
    monkeypatch.setattr(sl, "_enter_listener", lambda: queue.Queue())
    start = time.monotonic()
    sl.run(sl.parse_steps("0.5:64,0.5:10,0:64"), ["a-b"], "http://x")
    # Two 0.5 s steps end at 1.0 s; the last PUT adds 0.25 s. Waiting the full duration after
    # each slow PUT (the old behaviour) would take 1.75 s.
    assert 1.15 < time.monotonic() - start < 1.55
