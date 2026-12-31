"""Runs the data work of the plan in the sandbox and stores what comes out. The decisions are made elsewhere."""
import hashlib
import json
import logging
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import yaml
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from backend.agents.training.algorithms import ALGORITHMS
from backend.aws import storage
from backend.db.models import Artifact, ModelVersion, Trial
from backend.integrations import service
from backend.integrations.base.tracking import Tracking
from backend.integrations.mlflow import MLflowTracking
from backend.integrations.snapshot import take_snapshot
from backend.sandbox import Limits, Sandbox, SandboxResult
from backend.sandbox.local_container import LocalContainerSandbox
from backend.settings import ROOT, Settings

from .records import LabError, Records, RunFacts

log = logging.getLogger(__name__)
NUMBERS = ("smallint", "integer", "bigint", "real", "double precision", "numeric")


class Lab(Records):
    def __init__(self, settings: Settings, sessions: sessionmaker[Session], sandbox: Sandbox | None = None,
                 tracking: Tracking | None = None, stopped: threading.Event | None = None):
        """Setting `stopped` ends the program that is running in the sandbox."""
        super().__init__(sessions)
        self._settings = settings
        limits = Limits.model_validate(yaml.safe_load((ROOT / "configs" / "sandbox.yaml").read_text(encoding="utf-8")))
        self.sandbox, self.tracking = sandbox or LocalContainerSandbox(settings, limits, stopped), tracking or MLflowTracking(settings)

    # Data

    def snapshot(self, run_id: UUID) -> dict:
        facts = self.facts(run_id)
        with self._sessions() as db:
            source = service.open_data_source(self._settings, db, facts.project_id)
        taken = take_snapshot(self._settings, source, facts.goal.table, run_id)
        self._artifact(run_id, "dataset", taken.uri, taken.sha256)
        columns = [{"name": c.name, "kind": _kind(c.type)} for c in source.get_schema(facts.goal.table).columns]
        return {**taken.model_dump(), "columns": columns}

    def validate(self, run_id: UUID) -> dict:
        """Quality report of the snapshot. Safe to repeat."""
        facts = self.facts(run_id)
        taken, goal = facts.result("snapshot"), facts.goal
        with self._work() as folder:
            data = storage.get(self._settings, taken["uri"], folder / "data.csv")
            return self.sandbox.run("validate", {
                "columns": taken["columns"], "target": goal.target_column, "entity": goal.entity_column, "time": goal.time_column,
                "excluded": facts.excluded, **facts.settings["validate"]}, {"data.csv": data}, folder / "out").result

    def split(self, run_id: UUID) -> dict:
        facts = self.facts(run_id)
        taken, goal = facts.result("snapshot"), facts.goal
        champion = self.champion(facts.model_name)
        unused = [*facts.excluded, *facts.result("validate")["excluded_columns"]]
        with self._work() as folder:
            inputs = {"data.csv": storage.get(self._settings, taken["uri"], folder / "data.csv")}
            if champion:
                inputs["previous.parquet"] = storage.get(self._settings, champion.bundle["trained_on"], folder / "previous.parquet")
            made = self.sandbox.run("split", {
                "columns": taken["columns"], "target": goal.target_column, "entity": goal.entity_column, "time": goal.time_column,
                "problem": goal.problem_type, "excluded": unused, "previous": champion is not None,
                **facts.settings["split"]}, inputs, folder / "out")
            files = {name: self._store(run_id, f"split/{name}.parquet", made.folder / f"{name}.parquet")
                     for name in ("train_x", "train_y", "test_x", "test_y", "test_all")}
        return {**made.result, "files": files, "champion": str(champion.id) if champion else None}

    # Features

    def try_features(self, run_id: UUID, code: str) -> SandboxResult:
        """Run feature code on the training rows. The outcome column is not available to it."""
        self.facts(run_id)
        with self._work() as folder:
            return self._features(run_id, code, "train", folder)

    def _features(self, run_id: UUID, code: str, part: str, folder: Path) -> SandboxResult:
        data = storage.get(self._settings, self.facts(run_id).result("split")["files"][f"{part}_x"], folder / f"{part}_x.parquet")
        return self.sandbox.run("features", {"code": code}, {"x.parquet": data}, folder / f"features-{part}")

    def _prepared(self, facts: RunFacts, part: str, folder: Path) -> Path:
        """Training or test rows after the feature code. Worked out once and then reused."""
        files, code = facts.result("split")["files"], facts.feature_code
        if not code:
            return storage.get(self._settings, files[f"{part}_x"], folder / f"{part}.parquet")
        bucket, key = self._settings.bucket("datasets"), f"runs/{facts.run_id}/features/{_digest(code)}/{part}.parquet"
        if not storage.exists(self._settings, bucket, key):
            made = self._features(facts.run_id, code, part, folder)
            storage.put(self._settings, bucket, key, made.folder / "x.parquet")
        return storage.get(self._settings, f"s3://{bucket}/{key}", folder / f"{part}.parquet")

    # Training

    def fit(self, run_id: UUID, algorithm: str, settings: list[dict]) -> list[Trial]:
        """Train and score one algorithm with one or more settings. A trial that was done before is not repeated."""
        facts = self.facts(run_id)
        allowed = facts.settings["train"]
        if algorithm not in allowed["algorithms"]:
            raise LabError(f"The approved plan does not include '{algorithm}'. It allows: {', '.join(allowed['algorithms'])}.")
        try:
            checked = [ALGORITHMS[algorithm].model_validate(s).model_dump() for s in settings]
        except ValidationError as error:
            raise LabError("Wrong settings. " + "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())) from error
        wanted = {_digest(algorithm, params, facts.feature_code): params for params in checked}
        known = {t.digest: t for t in self.trials(run_id)}
        new = {digest: params for digest, params in wanted.items() if digest not in known}
        left = allowed["max_trials"] - len(known)
        if len(new) > left:
            raise LabError(f"The approved plan allows {allowed['max_trials']} trials. {max(left, 0)} are left.")
        if new:
            self._train(facts, algorithm, new)
        done = {t.digest: t for t in self.trials(run_id)}
        return [done[digest] for digest in wanted]

    def _train(self, facts: RunFacts, algorithm: str, new: dict[str, dict]) -> None:
        split, metric = facts.result("split"), facts.goal.metric
        with self._work() as folder:
            made = self.sandbox.run("fit", {
                "algorithm": algorithm, "settings": list(new.values()), "problem": facts.goal.problem_type, "by_time": split["by_time"]},
                {"x.parquet": self._prepared(facts, "train", folder),
                 "y.parquet": storage.get(self._settings, split["files"]["train_y"], folder / "y.parquet")}, folder / "out")
            for number, ((digest, params), outcome) in enumerate(zip(new.items(), made.result, strict=True)):
                model = (made.folder / f"model-{number}.joblib").replace(made.folder / "model.joblib")
                with self._sessions() as db:
                    count = db.scalar(select(func.count()).select_from(Trial).where(Trial.run_id == facts.run_id, Trial.algorithm == algorithm))
                name = f"{algorithm}-{count + 1}"
                ref = self.tracking.log_trial(
                    facts.model_name, name, {"algorithm": algorithm, **params},
                    {f"cv_{m}": s["mean"] for m, s in outcome["scores"].items()},
                    {"platform_run": str(facts.run_id), "main_metric": metric}, [model])
                with self._sessions.begin() as db:
                    db.add(Trial(run_id=facts.run_id, name=name, digest=digest, algorithm=algorithm, params=params,
                                 scores=outcome["scores"], threshold=outcome["threshold"], tracking_ref=ref))

    # Evaluation

    def measure(self, run_id: UUID) -> dict:
        """Score the chosen trial on the test rows. This is the only place where they are used."""
        facts = self.facts(run_id)
        split, goal, trial = facts.result("split"), facts.goal, self._chosen(facts)
        with self._sessions() as db:
            champion = db.get_one(ModelVersion, UUID(split["champion"])) if split["champion"] else None
            champion_trial = db.get_one(Trial, champion.trial_id) if champion else None
        with self._work() as folder:
            inputs = {f"{part}_y.parquet": storage.get(self._settings, split["files"][f"{part}_y"], folder / f"{part}_y.parquet")
                      for part in ("train", "test")}
            inputs["candidate_x.parquet"] = self._prepared(facts, "test", folder)
            inputs["candidate.joblib"] = self.tracking.download(trial.tracking_ref, "model.joblib", folder / "candidate.joblib")
            if champion:
                raw = storage.get(self._settings, split["files"]["test_all"], folder / "test_all.parquet")
                made = self.sandbox.run("features", {"code": champion.bundle["feature_code"], "signature": champion.bundle["signature"]},
                                        {"x.parquet": raw}, folder / "champion")
                inputs["champion_x.parquet"] = made.folder / "x.parquet"
                inputs["champion.joblib"] = self.tracking.download(champion_trial.tracking_ref, "model.joblib", folder / "champion.joblib")
            measured = self.sandbox.run("evaluate", {
                "problem": goal.problem_type, "metric": goal.metric, "threshold": trial.threshold,
                "champion": {"threshold": champion_trial.threshold} if champion else None}, inputs, folder / "out").result
        checks = {"clearly_better_than_baseline": measured["comparison"]["baseline"]["clearly_better"]}
        if champion:
            checks["clearly_better_than_model_in_use"] = measured["comparison"]["champion"]["clearly_better"]
        if goal.minimum_quality is not None:
            reached = measured["scores"]["candidate"][goal.metric]
            checks["reaches_minimum_quality"] = (reached <= goal.minimum_quality if goal.metric in ("mae", "rmse")
                                                 else reached >= goal.minimum_quality)
        return {**measured, "candidate": trial.name, "model_in_use": champion.version if champion else None,
                "checks": checks, "good_enough": all(checks.values())}

    def _chosen(self, facts: RunFacts) -> Trial:
        name = facts.result("train")["best_trial"]
        return next(t for t in self.trials(facts.run_id) if t.name == name)

    # Registry

    def register(self, run_id: UUID) -> dict:
        facts = self.facts(run_id)
        trial, split, measured = self._chosen(facts), facts.result("split"), facts.result("measure")
        version = self.tracking.register(facts.model_name, trial.tracking_ref)
        bundle = {"model": facts.model_name, "version": version, "signature": split["signature"], "feature_code": facts.feature_code,
                  "problem": facts.goal.problem_type, "metric": facts.goal.metric, "threshold": trial.threshold, "labels": split["labels"],
                  "table": facts.goal.table, "entity": facts.goal.entity_column, "target": facts.goal.target_column,
                  "trained_on": split["files"]["train_y"], "reference": split["files"]["train_x"], "test_x": split["files"]["test_x"]}
        with self._work() as folder:
            path = folder / "bundle.json"
            path.write_text(json.dumps(bundle), encoding="utf-8")
            self.tracking.add_file(trial.tracking_ref, path)
            digest = storage.sha256(self.tracking.download(trial.tracking_ref, "model.joblib", folder / "model.joblib"))
        with self._sessions.begin() as db:
            row = db.scalar(select(ModelVersion).where(ModelVersion.run_id == run_id))
            if row is None:
                row = ModelVersion(project_id=facts.project_id, mlflow_model=facts.model_name, version=version, run_id=run_id,
                                   trial_id=trial.id, bundle=bundle, metrics=measured["scores"]["candidate"])
                db.add(row)
                db.flush()
            result = {"model": row.mlflow_model, "version": row.version, "model_version_id": str(row.id)}
        self._artifact(run_id, "model", f"mlflow-artifacts:/{trial.tracking_ref}/artifacts/model", digest)
        return result

    def champion(self, model: str) -> ModelVersion | None:
        with self._sessions() as db:
            return db.scalar(select(ModelVersion).where(ModelVersion.mlflow_model == model, ModelVersion.status == "champion"))

    # Watching a deployed model

    def monitor(self, version: ModelVersion, recent: list[dict], known: list[tuple[float, float]], threshold: float | None,
                psi_limit: float, min_known: int) -> dict:
        with self._work() as folder:
            (folder / "recent.json").write_text(json.dumps(recent), encoding="utf-8")
            return self.sandbox.run("monitor", {
                "signature": version.bundle["signature"], "problem": version.bundle["problem"], "threshold": threshold,
                "known": known, "psi_limit": psi_limit, "min_known": min_known},
                {"reference.parquet": storage.get(self._settings, version.bundle["reference"], folder / "reference.parquet"),
                 "recent.json": folder / "recent.json"}, folder / "out").result

    # Helpers

    @contextmanager
    def _work(self) -> Iterator[Path]:
        with tempfile.TemporaryDirectory() as folder:
            yield Path(folder)

    def _store(self, run_id: UUID, name: str, path: Path) -> str:
        uri = storage.put(self._settings, self._settings.bucket("datasets"), f"runs/{run_id}/{name}", path)
        self._artifact(run_id, "dataset", uri, storage.sha256(path))
        return uri

    def _artifact(self, run_id: UUID, kind: Literal["dataset", "model", "report"], uri: str, sha256: str) -> None:
        with self._sessions.begin() as db:
            row = db.scalar(select(Artifact).where(Artifact.run_id == run_id, Artifact.uri == uri))
            if row is None:
                row = Artifact(run_id=run_id, kind=kind, uri=uri)
                db.add(row)
            row.hash, row.mirrored_at = sha256, func.now()


def _kind(sql_type: str) -> str:
    if sql_type.endswith("[]"):
        return "category"
    if sql_type.startswith(NUMBERS):
        return "number"
    return "date" if sql_type.startswith(("date", "timestamp")) else "category"


def _digest(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]
