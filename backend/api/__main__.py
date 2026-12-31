"""python -m backend.api"""
import logging
from urllib.parse import urlsplit

import uvicorn

from backend.settings import get_settings

from .app import create_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
settings = get_settings()
logging.info("the platform is at %s", settings.api_url)
uvicorn.run(create_app(settings), host="127.0.0.1", port=urlsplit(settings.api_url).port, log_level="warning",
            timeout_graceful_shutdown=2)  # open pages keep a connection for live updates
