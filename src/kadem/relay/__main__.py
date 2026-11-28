"""`python -m kadem.relay`: run the relay on port 8800 (host from `KADEM_RELAY_HOST`)."""

import os

import uvicorn

from kadem.relay.server import create_app


def main() -> None:
    host = os.environ.get("KADEM_RELAY_HOST", "0.0.0.0")
    port = int(os.environ.get("KADEM_RELAY_PORT", "8800"))
    uvicorn.run(create_app(), host=host, port=port)


if __name__ == "__main__":
    main()
