"""Which parts of the platform are running."""
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from backend.aws.clients import AWS_ERRORS, platform_client
from backend.db.engine import WORKER
from backend.local_http import http
from backend.runtime.jobs import QUEUE
from backend.settings import Settings

from .schemas import Service


def services(settings: Settings, sessions: sessionmaker[Session]) -> list[Service]:
    def aws() -> str | None:
        try:
            platform_client("sqs", settings).get_queue_url(QueueName=settings.name(QUEUE))
        except AWS_ERRORS as error:
            return f"Cannot be used ({type(error).__name__}). After a restart of the emulator, run: python -m backend.aws.bootstrap"

    def worker() -> str | None:
        with sessions() as db:
            running = db.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE application_name = :name AND datname = current_database()"),
                                {"name": WORKER})
        return None if running else "Not running, so runs do not move on. Start it with: python -m backend.worker"

    def web(url: str, start: str) -> Callable[[], str | None]:
        def ask() -> str | None:
            try:
                http.get(url, timeout=3).raise_for_status()
            except httpx.HTTPError:
                return f"Does not answer. Start it with: {start}"
        return ask

    checks = {
        "AWS Emulator" if settings.aws_mode == "emulator" else "AWS": aws,
        "Worker": worker,
        "Agent service": web(f"{settings.agent_service_url}/ping", "python -m backend.agent_service"),
        "Prediction API": web(f"{settings.prediction_api_url}/health", "python -m backend.prediction_api"),
        "MLflow": web(f"{settings.mlflow_url}/health", "docker-compose, see infra/README.md"),
    }
    with ThreadPoolExecutor(len(checks)) as pool:
        problems = pool.map(lambda check: check(), checks.values())
        return [Service(name=name, ok=problem is None, detail=problem or "Running") for name, problem in zip(checks, problems, strict=True)]
