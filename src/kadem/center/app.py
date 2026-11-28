"""Center HTTP/WebSocket app (contract 6.2): state API, panel push, reset, temporary list page."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse

from kadem.center.relay_client import monotonic_ms, run_relay_client
from kadem.center.state import CenterState

log = logging.getLogger("kadem.center")

PUSH_INTERVAL_S = 0.25
WEB_DIR = Path(__file__).resolve().parents[3] / "web" / "center"
DEFAULT_RELAY_URL = "ws://127.0.0.1:8800"


def create_app(
    state: CenterState | None = None,
    relay_url: str | None = None,
    connect_relay: bool = True,
) -> FastAPI:
    state = state or CenterState()
    relay_url = relay_url or os.environ.get("KADEM_RELAY_URL", DEFAULT_RELAY_URL)
    panels: set[WebSocket] = set()

    async def push_loop() -> None:
        """Close quiet utterances and push the snapshot to every panel when something changed."""
        sent = -1
        while True:
            state.tick(monotonic_ms())
            if state.version != sent and panels:
                text = json.dumps(state.snapshot(), ensure_ascii=False)
                for ws in list(panels):
                    try:
                        await ws.send_text(text)
                    except (WebSocketDisconnect, RuntimeError):
                        panels.discard(ws)
                sent = state.version
            await asyncio.sleep(PUSH_INTERVAL_S)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        stop = asyncio.Event()
        tasks = [asyncio.create_task(push_loop())]
        if connect_relay:
            tasks.append(asyncio.create_task(run_relay_client(relay_url, state, stop=stop)))
        try:
            yield
        finally:
            stop.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(title="Kadem 112 center", lifespan=lifespan)
    app.state.center = state

    @app.get("/")
    async def root() -> RedirectResponse:
        return RedirectResponse("/panel")

    @app.get("/panel")
    async def panel_page() -> FileResponse:
        # Temporary list page; the comparison panel replaces it in #16.
        return FileResponse(WEB_DIR / "index.html")

    @app.get("/api/state")
    async def get_state() -> dict[str, Any]:
        return state.snapshot()

    @app.post("/api/reset")
    async def reset() -> dict[str, Any]:
        state.reset()
        return state.snapshot()

    @app.websocket("/ws/panel")
    async def panel_ws(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_text(json.dumps(state.snapshot(), ensure_ascii=False))
        panels.add(ws)
        try:
            while True:
                await ws.receive_text()  # panels only listen; this waits for the disconnect
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            panels.discard(ws)

    return app
