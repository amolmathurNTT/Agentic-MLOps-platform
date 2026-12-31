"""python -m backend.worker"""
import logging
import threading

from backend.db.engine import WORKER, platform_engine
from backend.runtime.agent_runner import LocalAgentRunner
from backend.settings import get_settings

from .worker import Worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
settings = get_settings()
logging.info("worker started")
try:
    Worker(settings, platform_engine(settings, WORKER), LocalAgentRunner(settings.agent_service_url)).run_forever(threading.Event())
except KeyboardInterrupt:
    logging.info("worker stopped")
