"""`python -m kadem.center`: run the 112 center on port 8900 (host from `KADEM_CENTER_HOST`).

With `ANTHROPIC_API_KEY` set and the `summary` extra installed, incident summaries come from Claude;
otherwise they come from the template (`kadem.center.summary`).
"""

import logging
import os

import uvicorn

from kadem.center.app import create_app
from kadem.center.state import CenterState
from kadem.center.summary import Summarizer, client_from_env


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    host = os.environ.get("KADEM_CENTER_HOST", "0.0.0.0")
    port = int(os.environ.get("KADEM_CENTER_PORT", "8900"))
    state = CenterState(summarizer=Summarizer(client_from_env()))
    uvicorn.run(create_app(state), host=host, port=port)


if __name__ == "__main__":
    main()
