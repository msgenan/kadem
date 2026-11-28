"""`python -m kadem.relay`: run the relay on port 8800.

It listens on `127.0.0.1` unless `KADEM_RELAY_HOST` says otherwise; open it to the network only
on purpose (`KADEM_RELAY_HOST=0.0.0.0`), because `PUT /api/links/{name}` has no auth.
"""

import os

import uvicorn

from kadem.relay.server import create_app

DEFAULT_HOST = "127.0.0.1"


def relay_host() -> str:
    """The listen address: `KADEM_RELAY_HOST`, or loopback when it is unset or empty."""
    return os.environ.get("KADEM_RELAY_HOST") or DEFAULT_HOST


def main() -> None:
    host = relay_host()
    port = int(os.environ.get("KADEM_RELAY_PORT", "8800"))
    uvicorn.run(create_app(), host=host, port=port)


if __name__ == "__main__":
    main()
