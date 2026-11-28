"""`python -m kadem.center`: run the 112 center on port 8900.

It listens on `127.0.0.1` unless `KADEM_CENTER_HOST` says otherwise; open it to the network only
on purpose (`KADEM_CENTER_HOST=0.0.0.0`), because `POST /api/reset` has no auth.

With `ANTHROPIC_API_KEY` set and the `summary` extra installed, incident summaries come from Claude;
otherwise they come from the template (`kadem.center.summary`).
"""

import logging
import os

import uvicorn

from kadem.center.app import create_app
from kadem.center.state import CenterState
from kadem.center.summary import Summarizer, client_from_env

DEFAULT_HOST = "127.0.0.1"


def center_host() -> str:
    """The listen address: `KADEM_CENTER_HOST`, or loopback when it is unset or empty."""
    return os.environ.get("KADEM_CENTER_HOST") or DEFAULT_HOST


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    host = center_host()
    port = int(os.environ.get("KADEM_CENTER_PORT", "8900"))
    state = CenterState(summarizer=Summarizer(client_from_env()))
    uvicorn.run(create_app(state), host=host, port=port)


if __name__ == "__main__":
    main()
