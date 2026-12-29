"""Run the tenant API: ``python -m backend``."""

import logging

import uvicorn

from backend.app import create_app
from backend.config import get_settings

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    settings = get_settings()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port)
