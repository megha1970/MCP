"""Run the MCP gateway: ``python -m gateway``."""

import logging
import sys

from gateway.config import get_settings
from gateway.server import build_server

if __name__ == "__main__":
    # stdout carries the MCP protocol on stdio; logs go to stderr.
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    settings = get_settings()
    server = build_server(settings)
    if settings.transport == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", host=settings.http_host, port=settings.http_port)
