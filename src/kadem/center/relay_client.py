"""Center as relay peer `112` (contract 4.1): connect, reconnect, feed messages into the state."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidURI

from kadem.center.state import CenterState

log = logging.getLogger("kadem.center.relay")

PEER = "112"
RETRY_S = (0.5, 1.0, 2.0, 5.0)


def monotonic_ms() -> int:
    return int(time.monotonic() * 1000)


def peer_url(relay_url: str) -> str:
    return relay_url.rstrip("/") + "/ws/peer"


async def run_relay_client(
    relay_url: str, state: CenterState, link: str = "main", stop: asyncio.Event | None = None
) -> None:
    """Stay connected until `stop` is set, reconnecting with backoff when the relay goes away."""
    stop = stop or asyncio.Event()
    attempt = 0
    while not stop.is_set():
        try:
            async with connect(peer_url(relay_url), open_timeout=5) as ws:
                await ws.send(json.dumps({"type": "hello", "peer": PEER, "link": link}))
                welcome = json.loads(await ws.recv())
                if welcome.get("type") != "welcome":
                    log.error("relay refused hello: %s", welcome)
                    raise ConnectionError("no welcome")
                log.info("connected to relay %s as %s", relay_url, PEER)
                state.set_relay_connected(True)
                attempt = 0
                await _pump(ws, state, stop)
        except InvalidURI:
            log.error("KADEM_RELAY_URL is not a websocket URL: %r", relay_url)
            return
        except (
            OSError,
            ConnectionClosed,
            ConnectionError,
            TimeoutError,
            json.JSONDecodeError,
        ) as exc:
            # ConnectionClosed with reason "peer_in_use" means another center is already connected.
            log.warning("relay connection lost (%s); retrying", exc)
        finally:
            state.set_relay_connected(False)
        if stop.is_set():
            break
        delay = RETRY_S[min(attempt, len(RETRY_S) - 1)]
        attempt += 1
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=delay)


async def _pump(ws, state: CenterState, stop: asyncio.Event) -> None:
    stopper = asyncio.create_task(stop.wait())
    try:
        while True:
            receiver = asyncio.create_task(ws.recv())
            done, _ = await asyncio.wait({receiver, stopper}, return_when=asyncio.FIRST_COMPLETED)
            if stopper in done:
                receiver.cancel()
                return
            raw = receiver.result()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                log.warning("relay sent non-JSON: %.200r", raw)
                continue
            if isinstance(msg, dict):
                state.handle(msg, monotonic_ms())
    finally:
        stopper.cancel()
