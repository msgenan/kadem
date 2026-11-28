"""Center HTTP/WebSocket app (contract 6.2): state API, panel push, live call, reset, pages."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from kadem.center.live import LiveHub
from kadem.center.relay_client import monotonic_ms, run_relay_client
from kadem.center.state import CenterState

log = logging.getLogger("kadem.center")

PUSH_INTERVAL_S = 0.25
LIVE_SEND_TIMEOUT_S = 0.5
PAGE_PREFIXES = ("/panel", "/live", "/static/")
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
    listeners: set[WebSocket] = set()
    hub = LiveHub()
    state.live_sink = hub.sink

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

    async def live_loop() -> None:
        """Fan the live call's PCM and text out to every `/ws/live` listener."""

        async def send(ws: WebSocket, item: bytes | str) -> None:
            try:
                coro = ws.send_bytes(item) if isinstance(item, bytes) else ws.send_text(item)
                await asyncio.wait_for(coro, LIVE_SEND_TIMEOUT_S)
            except (WebSocketDisconnect, RuntimeError, TimeoutError):
                listeners.discard(ws)  # a stuck or closed listener must not hold up the others
            except Exception:
                log.exception("dropping a /ws/live listener")
                listeners.discard(ws)

        while True:
            item = await hub.next()  # decodes audio; Mimi in a worker thread
            await asyncio.gather(
                *(send(ws, item) for ws in list(listeners)), return_exceptions=True
            )

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        stop = asyncio.Event()
        tasks = [asyncio.create_task(push_loop()), asyncio.create_task(live_loop())]
        if connect_relay:
            hub.warm_up()  # load Mimi in the background so tier 2 plays from its first frame
            tasks.append(asyncio.create_task(run_relay_client(relay_url, state, stop=stop)))
        try:
            yield
        finally:
            stop.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            state.summarizer.close()

    app = FastAPI(title="Kadem 112 center", lifespan=lifespan)
    app.state.center = state

    @app.middleware("http")
    async def revalidate_pages(request: Request, call_next: Any) -> Response:
        """Pages and static files change during rehearsals; make browsers revalidate them."""
        response: Response = await call_next(request)
        if request.url.path.startswith(PAGE_PREFIXES):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/")
    async def root() -> RedirectResponse:
        return RedirectResponse("/panel")

    @app.get("/panel")
    async def panel_page() -> FileResponse:
        return FileResponse(WEB_DIR / "panel.html")

    @app.get("/live")
    async def live_page() -> FileResponse:
        return FileResponse(WEB_DIR / "live.html")

    @app.get("/api/state")
    async def get_state() -> dict[str, Any]:
        return state.snapshot()

    @app.post("/api/reset")
    async def reset() -> dict[str, Any]:
        state.reset()
        hub.reset()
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

    @app.websocket("/ws/live")
    async def live_ws(ws: WebSocket) -> None:
        await ws.accept()
        listeners.add(ws)
        try:
            while True:
                await ws.receive_text()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            listeners.discard(ws)

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
