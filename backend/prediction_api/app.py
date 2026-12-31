"""Answers prediction requests with the model that is in use. Every answer is logged, so that drift can be found."""
import logging
import threading
import time
from datetime import datetime
from typing import Any
from uuid import UUID

import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from backend.db.engine import platform_engine
from backend.db.models import ModelVersion, PredictionLog
from backend.integrations.base import ConnectorError
from backend.local_http import http
from backend.runtime.deployment import Deployment
from backend.runtime.lab import Lab
from backend.runtime.monitoring import metric
from backend.settings import Settings

log = logging.getLogger(__name__)


class Row(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entity_id: str = Field(default="", max_length=200, description="Your own number for this row. Needed to compare with the real outcome later")
    features: dict[str, Any]


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rows: list[Row] = Field(min_length=1, max_length=500)


class Answer(BaseModel):
    model: str
    version: int
    predictions: list[dict]


def check(features: dict[str, Any], signature: list[dict]) -> dict[str, Any]:
    """Raises ValueError if the values do not fit the columns the model was trained on. Empty values are fine."""
    names = [c["name"] for c in signature]
    if missing := [n for n in names if n not in features]:
        raise ValueError(f"missing: {', '.join(missing)}")
    if extra := [n for n in features if n not in names]:
        raise ValueError(f"unknown: {', '.join(extra)}")
    clean = {}
    for column in signature:
        name, value = column["name"], features[column["name"]]
        if value is not None and not isinstance(value, (str, int, float, bool)):
            raise ValueError(f"'{name}' must be a single value")
        try:
            if value is None or value == "":
                clean[name] = None
            elif column["kind"] == "number":
                clean[name] = float(value)
                if clean[name] - clean[name] != 0:  # infinite, or not a number
                    raise ValueError
            elif column["kind"] == "date":
                clean[name] = datetime.fromisoformat(str(value)).isoformat()
            else:
                clean[name] = str(value).lower()[0] if isinstance(value, bool) else str(value)  # Postgres exports t and f
        except ValueError as error:
            raise ValueError(f"'{name}' must be a {column['kind']}") from error
    return clean


def create_app(settings: Settings, deployment: Deployment | None = None) -> FastAPI:
    sessions = sessionmaker(platform_engine(settings), expire_on_commit=False)
    deployment = deployment or Deployment(settings, sessions, Lab(settings, sessions))
    app, urls, lock = FastAPI(title="Prediction API"), {}, threading.Lock()

    def ask(version_id: UUID, rows: list[dict]) -> list[dict]:
        for last_try in (False, True):
            with lock:
                if version_id not in urls:
                    urls[version_id] = deployment.url(version_id)
                url = urls[version_id]
            try:
                reply = http.post(f"{url}/predict", json=rows, timeout=30)
                reply.raise_for_status()
                return reply.json()
            except httpx.TransportError:  # the model server is gone. Start it again, once
                with lock:
                    if urls.get(version_id) == url:
                        del urls[version_id]
                if last_try:
                    raise
        raise AssertionError("not reached")

    def record(version_id: UUID, rows: list[tuple[str, dict]], answers: list[dict], latency: float) -> None:
        """After the answer was sent, so a problem here never costs the caller the prediction."""
        try:
            with sessions.begin() as db:
                db.add_all([PredictionLog(model_version_id=version_id, entity_id=entity, features=features, prediction=answer["value"],
                                          latency_ms=latency) for (entity, features), answer in zip(rows, answers, strict=True)])
        except Exception:
            log.exception("predictions could not be logged")
            count_error(version_id)
        report("PredictionLatency", version_id, latency, "Milliseconds")

    def report(name: str, version_id: UUID, value: float, unit: str) -> None:
        try:
            metric(settings, name, version_id, value, unit)
        except Exception as error:
            log.warning("metric %s could not be sent: %s", name, error)

    def count_error(version_id: UUID) -> None:
        report("PredictionErrors", version_id, 1, "Count")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.post("/predict/{model}")
    def predict(model: str, question: Question, background: BackgroundTasks) -> Answer:
        with sessions() as db:
            version = db.scalar(select(ModelVersion).where(ModelVersion.mlflow_model == model, ModelVersion.status == "champion"))
        if version is None:
            raise HTTPException(404, f"No model named '{model}' is in use.")
        try:
            rows = [(row.entity_id, check(row.features, version.bundle["signature"])) for row in question.rows]
        except ValueError as error:
            raise HTTPException(422, f"The features do not fit the model: {error}.") from error
        started = time.perf_counter()
        try:
            answers = ask(version.id, [features for _, features in rows])
        except (httpx.HTTPError, ConnectorError) as error:
            log.error("version %s of %s cannot answer: %s", version.version, model, error)
            threading.Thread(target=count_error, args=[version.id], daemon=True).start()
            raise HTTPException(503, "The model cannot answer right now.") from error
        background.add_task(record, version.id, rows, answers, (time.perf_counter() - started) * 1000)
        return Answer(model=model, version=version.version, predictions=[
            {"entity_id": entity, **answer} for (entity, _), answer in zip(rows, answers, strict=True)])

    return app
