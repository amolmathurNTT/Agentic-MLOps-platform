"""Watches deployed models: schedule, alarms, checks, and the proposal to train again."""
import csv
import json
import logging
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from backend.aws import storage
from backend.aws.bootstrap import queue_arn, scheduler_role
from backend.aws.clients import platform_client
from backend.db.models import Artifact, GroundTruth, ModelVersion, MonitorReport, PredictionLog, Run
from backend.guardrails import audit
from backend.guardrails.approvals import ENDED
from backend.guardrails.budgets import Budget
from backend.integrations import service
from backend.integrations.base import ConnectorError
from backend.settings import ROOT, Settings

from . import jobs
from .lab import Lab

log = logging.getLogger(__name__)
NAMESPACE = "AgenticMLOps"
QUEUE = "monitor-jobs"


class MonitorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    min_rows: int = Field(ge=50)
    window_rows: int = Field(gt=0)
    psi_limit: float = Field(gt=0)
    max_metric_drop: float = Field(gt=0)
    min_known: int = Field(ge=50)
    quiet_days: float = Field(ge=0)
    outcomes_from_source: bool

    @classmethod
    def load(cls, path: Path = ROOT / "configs" / "monitoring.yaml") -> "MonitorConfig":
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def metric(settings: Settings, name: str, version_id: UUID, value: float, unit: str = "None") -> None:
    platform_client("cloudwatch", settings).put_metric_data(Namespace=settings.name(NAMESPACE), MetricData=[{
        "MetricName": name, "Value": value, "Unit": unit, "Dimensions": [{"Name": "ModelVersion", "Value": str(version_id)}]}])


# Schedule and alarms

def arrange(settings: Settings, version: ModelVersion) -> None:
    """Create or update the schedule and the alarms of a deployed model. Safe to repeat."""
    sqs, scheduler = platform_client("sqs", settings), platform_client("scheduler", settings)
    hours = version.monitoring["check_every_hours"]
    schedule = {
        "Name": _schedule(settings, version.id), "FlexibleTimeWindow": {"Mode": "OFF"},
        "ScheduleExpression": f"rate({hours} hour{'s' if hours != 1 else ''})",
        "Target": {"Arn": queue_arn(sqs, sqs.get_queue_url(QueueName=settings.name(QUEUE))["QueueUrl"]),
                   "RoleArn": scheduler_role(settings), "Input": json.dumps({"model_version_id": str(version.id)})}}
    try:
        scheduler.create_schedule(**schedule)
    except scheduler.exceptions.ConflictException:
        scheduler.update_schedule(**schedule)
    topic = platform_client("sns", settings).create_topic(Name=settings.name("model-alarms"))["TopicArn"]
    cloudwatch = platform_client("cloudwatch", settings)
    for name, statistic, limit in (("DriftShare", "Maximum", version.monitoring["drift_share"]), ("PredictionErrors", "Sum", 5)):
        cloudwatch.put_metric_alarm(
            AlarmName=_alarm(settings, name, version.id), Namespace=settings.name(NAMESPACE), MetricName=name, Statistic=statistic,
            Dimensions=[{"Name": "ModelVersion", "Value": str(version.id)}], Period=300, EvaluationPeriods=1, Threshold=limit,
            ComparisonOperator="GreaterThanThreshold", TreatMissingData="notBreaching", AlarmActions=[topic])


def dismiss(settings: Settings, version_id: UUID) -> None:
    """Stop watching a model that is no longer in use."""
    scheduler = platform_client("scheduler", settings)
    try:
        scheduler.delete_schedule(Name=_schedule(settings, version_id))
    except scheduler.exceptions.ResourceNotFoundException:
        pass
    platform_client("cloudwatch", settings).delete_alarms(
        AlarmNames=[_alarm(settings, name, version_id) for name in ("DriftShare", "PredictionErrors")])


def arrange_all(settings: Settings, db: Session) -> int:
    """After a restart of the emulator, which forgets schedules and alarms."""
    versions = db.scalars(select(ModelVersion).where(ModelVersion.status == "champion", ModelVersion.monitoring.is_not(None))).all()
    for version in versions:
        arrange(settings, version)
    return len(versions)


def _schedule(settings: Settings, version_id: UUID) -> str:
    return settings.name(f"drift-{version_id.hex}")


def _alarm(settings: Settings, name: str, version_id: UUID) -> str:
    return settings.name(f"{name}-{version_id}")


def read_message(body: str) -> UUID | None:
    """The model version a message is about. It comes from the schedule, from a user, or from an alarm through SNS."""
    try:
        message = json.loads(body)
        if "Message" in message:
            return UUID(json.loads(message["Message"])["AlarmName"][-36:])
        return UUID(str(message["model_version_id"]))
    except (ValueError, KeyError, TypeError):
        return None


# Checks

class Monitoring:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session], lab: Lab, config: MonitorConfig | None = None):
        self._settings, self._sessions, self._lab, self._config = settings, sessions, lab, config or MonitorConfig.load()

    def set_up(self, version_id: UUID, wishes: dict) -> dict:
        with self._sessions.begin() as db:
            version = db.get_one(ModelVersion, version_id)
            version.monitoring = wishes
            others = db.scalars(select(ModelVersion.id).where(
                ModelVersion.mlflow_model == version.mlflow_model, ModelVersion.id != version_id, ModelVersion.monitoring.is_not(None))).all()
        arrange(self._settings, version)
        for other in others:
            dismiss(self._settings, other)
        return {**wishes, "schedule": _schedule(self._settings, version_id)}

    def check(self, version_id: UUID) -> UUID | None:
        """Compare recent use with the training data. Returns the run that proposes to train again, if there is a new one."""
        config = self._config
        with self._sessions() as db:
            version = db.get(ModelVersion, version_id)
            if version is None or version.status != "champion" or version.monitoring is None:
                return None
            recent = db.scalars(select(PredictionLog).where(PredictionLog.model_version_id == version_id)
                                .order_by(PredictionLog.id.desc()).limit(config.window_rows)).all()
        if len(recent) < config.min_rows:
            self._report(version, "drift", {"skipped": f"Only {len(recent)} recent predictions. At least {config.min_rows} are needed."}, False)
            return None
        if config.outcomes_from_source and version.bundle["entity"]:
            try:
                self._read_outcomes(version, {p.entity_id for p in recent if p.entity_id})
            except ConnectorError as error:  # drift can be checked without it
                log.warning("real outcomes could not be read: %s", error)
        measured = self._lab.monitor(version, [p.features for p in recent], self._known(version_id, recent),
                                     version.bundle["threshold"], config.psi_limit, config.min_known)
        limit = version.monitoring["drift_share"]
        drift = {key: measured[key] for key in ("rows", "columns", "drift_share")} | {"limit": limit}
        drifted = measured["drift_share"] > limit
        self._report(version, "drift", drift, drifted)
        metric(self._settings, "DriftShare", version_id, measured["drift_share"])
        quality, worse = None, False
        if measured["scores"] is not None:
            name = version.bundle["metric"]
            before, now = version.metrics[name], measured["scores"][name]
            drop = now - before if name in ("mae", "rmse") else before - now
            accepted = config.max_metric_drop * (abs(before) if name in ("mae", "rmse") else 1)
            quality, worse = {"metric": name, "before": before, "now": now, "accepted_drop": accepted,
                              "rows": measured["rows_with_known_outcome"]}, drop > accepted
            self._report(version, "performance", quality, worse)
        if not (drifted or worse):
            return None
        return self._propose(version, {"drift": drift, "quality": quality})

    def _known(self, version_id: UUID, recent: list[PredictionLog]) -> list[tuple[float, float]]:
        with self._sessions() as db:
            actual = dict(db.execute(select(GroundTruth.entity_id, GroundTruth.actual).where(GroundTruth.model_version_id == version_id)).all())
        latest = {p.entity_id: p.prediction for p in reversed(recent)}
        return [(said, actual[entity]) for entity, said in latest.items() if entity in actual]

    def _read_outcomes(self, version: ModelVersion, entities: set[str]) -> None:
        bundle, rows = version.bundle, {}
        with self._sessions() as db:
            source = service.open_data_source(self._settings, db, version.project_id)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "table.csv"
            source.export(bundle["table"], path)
            with path.open(encoding="utf-8", newline="") as file:
                for row in csv.DictReader(file):
                    value = as_number(row[bundle["target"]], bundle["labels"])
                    if row[bundle["entity"]] in entities and value is not None:
                        rows[row[bundle["entity"]]] = value
        with self._sessions.begin() as db:
            save_outcomes(db, version.id, rows)

    def _report(self, version: ModelVersion, kind: str, payload: dict, breached: bool) -> None:
        with self._sessions.begin() as db:
            report = MonitorReport(model_version_id=version.id, kind=kind, payload=audit.clean(payload), breached=breached)
            db.add(report)
            db.flush()
            key = f"{version.id}/{report.id}-{kind}.json"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "report.json"
            path.write_text(json.dumps({"model": version.mlflow_model, "version": version.version, "breached": breached, **payload}),
                            encoding="utf-8")
            uri = storage.put(self._settings, self._settings.bucket("reports"), key, path)
            with self._sessions.begin() as db:
                db.add(Artifact(run_id=version.run_id, kind="report", uri=uri, hash=storage.sha256(path)))

    def _propose(self, version: ModelVersion, report: dict) -> UUID | None:
        """Start a run that explains the problem and asks the user.

        Not while another one is open, and not again soon: training again does not cure every drift.
        """
        budget, quiet = Budget.load(), func.now() - timedelta(days=self._config.quiet_days)
        with self._sessions.begin() as db:
            db.scalars(select(ModelVersion).where(ModelVersion.id == version.id).with_for_update()).one()
            if db.scalar(select(Run.id).where(
                    Run.parent_run_id == version.run_id, Run.trigger == "retrain",
                    or_(Run.status.not_in(ENDED), func.coalesce(Run.ended_at, Run.started_at) > quiet)).limit(1)) is not None:
                return None
            parent = db.get_one(Run, version.run_id)
            run = Run(request_id=parent.request_id, started_by="platform", parent_run_id=parent.id, trigger="retrain",
                      budget_limit=budget.cost_limit, step_limit=budget.step_limit)
            db.add(run)
            db.flush()
            audit.record(db, "platform", "run.started", "retrain", run_id=run.id, model=version.mlflow_model, report=report)
            run_id = run.id
        jobs.enqueue(self._settings, self._sessions, run_id)
        return run_id


def save_outcomes(db: Session, version_id: UUID, actual: dict[str, float]) -> None:
    """What really happened, by entity. A newer value replaces an older one."""
    if not actual:
        return
    now = datetime.now(timezone.utc)
    new = insert(GroundTruth).values([{"model_version_id": version_id, "entity_id": e, "actual": v, "observed_at": now}
                                      for e, v in actual.items()])
    db.execute(new.on_conflict_do_update(index_elements=["model_version_id", "entity_id"],
                                         set_={"actual": new.excluded.actual, "observed_at": new.excluded.observed_at}))


def latest_breach(db: Session, version_id: UUID) -> dict:
    """What the last check found, for the supervisor."""
    found = {}
    for kind, name in (("drift", "drift"), ("performance", "quality")):
        report = db.scalar(select(MonitorReport).where(MonitorReport.model_version_id == version_id, MonitorReport.kind == kind)
                           .order_by(MonitorReport.ts.desc()).limit(1))
        found[name] = report and {**report.payload, "limit_passed": report.breached}
    return found


def request_check(settings: Settings, version_id: UUID) -> None:
    """Check now, without waiting for the schedule."""
    sqs = platform_client("sqs", settings)
    sqs.send_message(QueueUrl=sqs.get_queue_url(QueueName=settings.name(QUEUE))["QueueUrl"],
                     MessageBody=json.dumps({"model_version_id": str(version_id)}))


def as_number(value: str, labels: list[str]) -> float | None:
    if value == "":
        return None
    if labels:
        return float(labels.index(value)) if value in labels else None
    return float(value)
