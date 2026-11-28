"""`python -m kadem.center`: run the 112 center on port 8900 (host from `KADEM_CENTER_HOST`)."""

import logging
import os

import uvicorn

from kadem.center.app import create_app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    host = os.environ.get("KADEM_CENTER_HOST", "0.0.0.0")
    port = int(os.environ.get("KADEM_CENTER_PORT", "8900"))
    uvicorn.run(create_app(), host=host, port=port)


if __name__ == "__main__":
    main()
