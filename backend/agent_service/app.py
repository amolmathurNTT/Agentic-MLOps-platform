"""The agent service. Follows the HTTP contract of Amazon Bedrock AgentCore Runtime."""
import threading
import time
from uuid import UUID

from fastapi import FastAPI
from pydantic import BaseModel
from sqlalchemy.orm import sessionmaker

from backend.db.engine import platform_engine
from backend.llm import create_provider
from backend.settings import Settings

from .executor import TaskExecutor


class Invocation(BaseModel):
    task_id: UUID


def create_app(settings: Settings) -> FastAPI:
    sessions = sessionmaker(platform_engine(settings), expire_on_commit=False)
    executor = TaskExecutor(settings, sessions, lambda: create_provider(settings.llm_config))
    create_provider(settings.llm_config)  # fail at start-up if the LLM settings are wrong
    app, lock = FastAPI(title="Agent service"), threading.Lock()
    app.state.active, app.state.changed = 0, int(time.time())

    def count(change: int) -> None:
        with lock:
            app.state.active += change
            app.state.changed = int(time.time())

    def work(task_id: UUID, attempt: int) -> None:
        try:
            executor.run(task_id, attempt)
        finally:
            count(-1)

    @app.post("/invocations")
    def invoke(body: Invocation) -> dict:
        attempt = executor.claim(body.task_id)
        if attempt is None:
            return {"status": "ignored"}  # already running or finished
        count(+1)
        threading.Thread(target=work, args=[body.task_id, attempt], daemon=True).start()
        return {"status": "accepted"}

    @app.get("/ping")
    def ping() -> dict:
        return {"status": "HealthyBusy" if app.state.active else "Healthy", "time_of_last_update": app.state.changed}

    return app
