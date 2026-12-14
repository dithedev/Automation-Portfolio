"""Run the API with an asyncio selector loop compatible with Psycopg on Windows."""

import asyncio
import sys

import uvicorn

from app.constants import APP_HOST_DEFAULT, APP_PORT_DEFAULT


def main() -> None:
    """Start uvicorn on a selector event loop (Windows-safe for Psycopg)."""
    config = uvicorn.Config(
        "app.main:app",
        host=APP_HOST_DEFAULT,
        port=APP_PORT_DEFAULT,
        loop="asyncio",
    )
    server = uvicorn.Server(config)
    try:
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            runner.run(server.serve())
    except KeyboardInterrupt:
        # Windows Ctrl+C often surfaces after uvicorn shutdown; exit quietly.
        return


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
