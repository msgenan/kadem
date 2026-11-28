"""Center ↔ relay with a fake relay: hello, welcome, an incoming call and an intro frame."""

import asyncio
import base64
import json

from websockets.asyncio.server import ServerConnection, serve

from kadem.center.relay_client import run_relay_client
from kadem.center.state import CenterState
from kadem.codecs import anlam

INTRO = anlam.encode(anlam.AnlamFields(counts=anlam.Counts(people=3, injured=1)))


async def test_center_registers_as_112_and_records_call() -> None:
    hellos: list[dict] = []

    async def fake_relay(ws: ServerConnection) -> None:
        hellos.append(json.loads(await ws.recv()))
        await ws.send(json.dumps({"type": "welcome", "peer": "112", "link": "main"}))
        await ws.send(
            json.dumps(
                {
                    "type": "call_incoming",
                    "call_id": "mac-1",
                    "to": "112",
                    "tier": 3,
                    "kadem": True,
                    "live": True,
                    "caller": {"id": "mac", "label": "Canlı arayan"},
                    "t_ms": 1_000,
                }
            )
        )
        await ws.send(
            json.dumps(
                {
                    "type": "frame",
                    "call_id": "mac-1",
                    "seq": 1,
                    "tier": 3,
                    "kind": "intro",
                    "t_send_ms": 1_100,
                    "t_recv_ms": 1_300,
                    "payload_b64": base64.b64encode(INTRO).decode(),
                }
            )
        )
        await ws.wait_closed()

    state = CenterState()
    stop = asyncio.Event()
    async with serve(fake_relay, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        client = asyncio.create_task(run_relay_client(f"ws://127.0.0.1:{port}", state, stop=stop))
        for _ in range(100):
            report = state.reports.get("mac-1")
            if report is not None and report.reached:
                break
            await asyncio.sleep(0.02)
        assert state.relay_connected
        stop.set()
        await asyncio.wait_for(client, timeout=5)

    assert hellos == [{"type": "hello", "peer": "112", "link": "main"}]
    report = state.reports["mac-1"]
    assert report.live and report.reached and report.t_first_info_ms == 1_300
    assert (report.people, report.injured) == (3, 1)
    assert not state.relay_connected
