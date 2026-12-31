"""python -m backend.agent_service"""
import logging
from urllib.parse import urlsplit

import uvicorn

from backend.settings import get_settings

from .app import create_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
settings = get_settings()
address = urlsplit(settings.agent_service_url)
uvicorn.run(create_app(settings), host=address.hostname, port=address.port, log_level="warning")
