"""`python -m kadem.edge`: caller app on port 8700 (relay address from `KADEM_RELAY_URL`)."""

import argparse
import logging
import os

import uvicorn

from kadem.edge.app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m kadem.edge", description=__doc__)
    parser.add_argument("--peer", default="mac", help="peer name on the relay (default: mac)")
    parser.add_argument("--link", default="main", help="relay link to use (default: main)")
    parser.add_argument("--host", default=os.environ.get("KADEM_EDGE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("KADEM_EDGE_PORT", "8700")))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    uvicorn.run(
        create_app(peer=args.peer, link=args.link, warm_up=True), host=args.host, port=args.port
    )


if __name__ == "__main__":
    main()
