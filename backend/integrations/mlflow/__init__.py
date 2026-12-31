"""MLflow through its HTTP interface, so that the platform does not need the large mlflow package."""
import time
from pathlib import Path

import httpx

from backend.aws import mirror
from backend.local_http import http
from backend.settings import Settings

from ..base import ConnectorError
from ..base.tracking import Tracking


class MLflowTracking(Tracking):
    def __init__(self, settings: Settings):
        self._settings = settings

    def _call(self, method: str, path: str, **options) -> httpx.Response:
        try:
            reply = http.request(method, f"{self._settings.mlflow_url}/api/2.0/{path}", timeout=60, **options)
        except httpx.HTTPError as error:
            raise ConnectorError(f"MLflow cannot be reached: {type(error).__name__}.") from error
        if reply.status_code >= 400 and _code(reply) not in ("RESOURCE_ALREADY_EXISTS", "RESOURCE_DOES_NOT_EXIST"):
            raise ConnectorError(f"MLflow refused {path} ({reply.status_code}): {reply.text[:300]}")
        return reply

    def _experiment(self, name: str) -> str:
        found = self._call("GET", "mlflow/experiments/get-by-name", params={"experiment_name": name})
        if found.status_code == 200:
            return found.json()["experiment"]["experiment_id"]
        made = self._call("POST", "mlflow/experiments/create", json={"name": name})
        return made.json()["experiment_id"] if made.status_code == 200 else self._experiment(name)  # someone else was faster

    def log_trial(self, experiment, name, params, metrics, tags, files) -> str:
        now = int(time.time() * 1000)
        experiment_id = self._experiment(experiment)
        run_id = self._call("POST", "mlflow/runs/create", json={
            "experiment_id": experiment_id, "run_name": name, "start_time": now,
            "tags": [{"key": k, "value": v} for k, v in tags.items()]}).json()["run"]["info"]["run_id"]
        self._call("POST", "mlflow/runs/log-batch", json={
            "run_id": run_id, "params": [{"key": k, "value": str(v)} for k, v in params.items()],
            "metrics": [{"key": k, "value": v, "timestamp": now, "step": 0} for k, v in metrics.items()]})
        ref = f"{experiment_id}/{run_id}"
        for file in files:
            self.add_file(ref, file)
        self._call("POST", "mlflow/runs/update", json={"run_id": run_id, "status": "FINISHED", "end_time": int(time.time() * 1000)})
        return ref

    def add_file(self, ref, path) -> None:
        with path.open("rb") as file:
            self._call("PUT", f"mlflow-artifacts/artifacts/{ref}/artifacts/model/{path.name}", content=file)
        mirror.push(self._settings, self._settings.mlflow_bucket, f"{ref}/artifacts/model/{path.name}")

    def download(self, ref: str, name: str, path: Path) -> Path:
        reply = self._call("GET", f"mlflow-artifacts/artifacts/{ref}/artifacts/model/{name}")
        if reply.status_code != 200:
            raise ConnectorError(f"MLflow has no file '{name}' for this trial.")
        path.write_bytes(reply.content)
        return path

    def register(self, model: str, ref: str) -> int:
        run_id = ref.split("/")[1]
        self._call("POST", "mlflow/registered-models/create", json={"name": model})  # fine if it exists
        known = self._call("GET", "mlflow/model-versions/search", params={"filter": f"run_id='{run_id}'"}).json()
        for version in known.get("model_versions", []):
            if version["name"] == model:
                return int(version["version"])
        return int(self._call("POST", "mlflow/model-versions/create", json={
            "name": model, "run_id": run_id, "source": f"mlflow-artifacts:/{ref}/artifacts/model"}).json()["model_version"]["version"])

    def set_champion(self, model: str, version: int) -> None:
        self._call("POST", "mlflow/registered-models/alias", json={"name": model, "alias": "champion", "version": str(version)})


def _code(reply: httpx.Response) -> str | None:
    try:
        return reply.json().get("error_code")
    except ValueError:
        return None
