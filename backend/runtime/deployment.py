"""Putting model versions into use and taking them back. The database decides which version answers."""
import json
import logging
from datetime import datetime, timezone
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.db.models import ModelVersion, Trial
from backend.guardrails import audit
from backend.integrations.base import ConnectorError
from backend.integrations.base.serving import ModelServer
from backend.integrations.serving import LocalModelServer
from backend.local_http import http
from backend.settings import Settings

from .lab import Lab

log = logging.getLogger(__name__)


class Deployment:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session], lab: Lab, server: ModelServer | None = None):
        self._settings, self._sessions, self._lab = settings, sessions, lab
        self._server = server or LocalModelServer(settings)

    def url(self, version_id: UUID) -> str:
        """Address of the running model. Starts it first if needed, for example after a reboot."""
        with self._sessions() as db:
            version = db.get_one(ModelVersion, version_id)
            ref = db.get_one(Trial, version.trial_id).tracking_ref
        folder = self._settings.models_dir / str(version_id)
        for name in ("model.joblib", "bundle.json"):
            if not (folder / name).exists():
                folder.mkdir(parents=True, exist_ok=True)
                part = self._lab.tracking.download(ref, name, folder / f".{name}.part")
                part.replace(folder / name)
        return self._server.ensure(version_id, folder)

    def deploy(self, version_id: UUID, user: str) -> dict:
        """Start the model, try it, then switch. The user has approved this. Safe to repeat."""
        with self._sessions() as db:
            version = db.get_one(ModelVersion, version_id)
        self._try_out(version, self.url(version_id))
        previous = self._switch(version, user, "model.deployed")
        return {"model": version.mlflow_model, "version": version.version, "replaced_version": previous}

    def rollback(self, model: str, user: str) -> ModelVersion:
        """Go back to the version that was in use before. Only a user can start this: it is not a tool."""
        with self._sessions() as db:
            current = db.scalar(select(ModelVersion).where(ModelVersion.mlflow_model == model, ModelVersion.status == "champion"))
            earlier = current and db.scalar(select(ModelVersion).where(
                ModelVersion.mlflow_model == model, ModelVersion.status == "archived", ModelVersion.deployed_at < current.deployed_at,
            ).order_by(ModelVersion.deployed_at.desc()).limit(1))
        if earlier is None:
            raise ConnectorError(f"There is no earlier version of '{model}' to go back to.")
        self._try_out(earlier, self.url(earlier.id))
        self._switch(earlier, user, "model.rolled_back")
        return earlier

    def _try_out(self, version: ModelVersion, url: str) -> None:
        """A model that cannot answer must never replace one that can."""
        empty = {column["name"]: None for column in version.bundle["signature"]}
        try:
            reply = http.post(f"{url}/predict", json=[empty], timeout=30)
        except httpx.HTTPError as error:
            raise ConnectorError(f"The new model does not answer: {type(error).__name__}.") from error
        if reply.status_code != 200:
            raise ConnectorError("The new model failed on a test request with empty values. The model in use was not changed.")

    def _switch(self, version: ModelVersion, user: str, action: str) -> int | None:
        with self._sessions.begin() as db:
            versions = db.scalars(select(ModelVersion).where(ModelVersion.mlflow_model == version.mlflow_model).with_for_update()).all()
            current = next((v for v in versions if v.status == "champion"), None)
            chosen = next(v for v in versions if v.id == version.id)
            if current is not None and current.id == chosen.id:
                replaced = None
            else:
                if current is not None:
                    current.status = "archived"
                    db.flush()  # only one champion at a time, also for a moment
                chosen.status, chosen.approved_by = "champion", user
                chosen.deployed_at = datetime.now(timezone.utc)
                replaced = current and current.version
                audit.record(db, user, action, version.mlflow_model, version=chosen.version, replaced=replaced)
        self._lab.tracking.set_champion(version.mlflow_model, version.version)
        for other in versions:  # the replaced one keeps running, for a quick way back
            if other.id not in (version.id, current and current.id):
                try:
                    self._server.stop(other.id)
                except ConnectorError as error:
                    log.warning("could not stop version %s: %s", other.version, error)
        return replaced


def example(settings: Settings, bundle: dict) -> tuple[str, dict]:
    """Address and body of a request that the prediction API takes."""
    row = {c["name"]: {"number": 0, "date": "2026-01-31"}.get(c["kind"], "text") for c in bundle["signature"]}
    return f"{settings.prediction_api_url}/predict/{bundle['model']}", {"rows": [{"entity_id": "1", "features": row}]}


def sample_request(settings: Settings, bundle: dict) -> str:
    url, body = example(settings, bundle)
    return f"POST {url} {json.dumps(body)}"
