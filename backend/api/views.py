"""Reads the platform tables and shapes them for the UI."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from uuid import UUID

import yaml
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.aws.clients import AWS_ERRORS, platform_client
from backend.db.models import (AgentEvent, Approval, Connector, GroundTruth, ModelVersion, MonitorReport, Plan, PredictionLog,
                               Question, Request, Run, StageExecution, Trial)
from backend.guardrails.approvals import ENDED
from backend.guardrails.budgets import Budget
from backend.guardrails.policy import Policy
from backend.runtime.data_check import DataRequirements
from backend.runtime.deployment import example
from backend.runtime.monitoring import NAMESPACE, MonitorConfig
from backend.settings import Settings

from .schemas import (Alarm, ApprovalOut, Bucket, CheckOut, ConnectorOut, ExperimentOut, ModelOut, MonitoredModel, PlanOut,
                      PlatformOut, QuestionOut, ReportOut, RunOut, RunSummary, StageOut, ToolRule, TrialOut, Usage)


def connector(row: Connector) -> ConnectorOut:
    checks = [CheckOut.model_validate(c) for c in (row.probe_result or {}).get("checks", [])]
    return ConnectorOut(id=row.id, category=row.category, impl=row.impl, status=row.status,
                        sampling_approved=row.sampling_approved, checks=checks)


# Runs

def _summary(run: Run, request: Request) -> dict:
    # A run that proposes to train again shares the request of the first run, so that date is not its own
    created = (run.started_at or run.enqueued_at or request.created_at) if run.trigger == "retrain" else request.created_at
    return {"id": run.id, "request": request.text, "status": run.status, "trigger": run.trigger, "current_stage": run.current_stage,
            "created_at": created, "ended_at": run.ended_at, "message": run.message, "ended": run.status in ENDED}


def run_list(db: Session, project_id: UUID, limit: int = 200) -> list[RunSummary]:
    rows = db.execute(select(Run, Request).join(Request).where(Request.project_id == project_id)).all()
    found = [RunSummary(**_summary(run, request)) for run, request in rows]
    return sorted(found, key=lambda r: r.created_at, reverse=True)[:limit]


def run_detail(db: Session, run_id: UUID) -> RunOut | None:
    found = db.execute(select(Run, Request).join(Request).where(Run.id == run_id)).first()
    if found is None:
        return None
    run, request = found
    plan = db.scalar(select(Plan).where(Plan.run_id == run_id).order_by(Plan.version.desc()).limit(1))
    stages = db.scalars(select(StageExecution).where(StageExecution.run_id == run_id).order_by(StageExecution.started_at)).all()
    usage = db.execute(select(
        AgentEvent.agent, func.count().filter(AgentEvent.kind == "tool_call"), func.sum(AgentEvent.tokens_in),
        func.sum(AgentEvent.tokens_out), func.sum(AgentEvent.cost)).where(AgentEvent.run_id == run_id)
        .group_by(AgentEvent.agent).order_by(func.min(AgentEvent.id))).all()
    return RunOut(
        **_summary(run, request), parent_run_id=run.parent_run_id, budget_limit=run.budget_limit, budget_used=run.budget_used,
        step_limit=run.step_limit, steps_used=run.steps_used,
        plan=plan and PlanOut(version=plan.version, approved_by=plan.approved_by, approved_at=plan.approved_at, **plan.graph),
        stages=[StageOut.model_validate(s) for s in stages],
        questions=questions(db, Question.run_id == run_id), approvals=approvals(db, Approval.run_id == run_id),
        usage=[Usage(agent=a, tool_calls=n, tokens_in=i, tokens_out=o, cost=c) for a, n, i, o, c in usage])


def questions(db: Session, *where) -> list[QuestionOut]:
    rows = db.execute(select(Question, Request.text).join(Run, Question.run_id == Run.id).join(Request, Run.request_id == Request.id)
                      .where(*where).order_by(Question.asked_at, Question.id)).all()
    return [QuestionOut(id=q.id, run_id=q.run_id, request=text, agent=q.agent, text=q.text, asked_at=q.asked_at, answer=q.answer,
                        answered_by=q.answered_by, answered_at=q.answered_at) for q, text in rows]


def open_questions(db: Session) -> list[QuestionOut]:
    return questions(db, Question.answer.is_(None), Run.status.not_in(ENDED))


def approvals(db: Session, *where) -> list[ApprovalOut]:
    rows = db.execute(select(Approval, Request.text).join(Run, Approval.run_id == Run.id).join(Request, Run.request_id == Request.id)
                      .where(*where).order_by(Approval.requested_at, Approval.id)).all()
    return [ApprovalOut(id=a.id, run_id=a.run_id, request=text, kind=a.kind, payload=a.requested_payload, requested_at=a.requested_at,
                        decision=a.decision, decided_by=a.decided_by, comment=a.comment, decided_at=a.decided_at) for a, text in rows]


def pending_approvals(db: Session) -> list[ApprovalOut]:
    return approvals(db, Approval.decision.is_(None), Run.status.not_in(ENDED))


def decided_approvals(db: Session) -> list[ApprovalOut]:
    return approvals(db, Approval.decision.is_not(None))[::-1][:100]


# Models

def experiments(settings: Settings, db: Session, project_id: UUID) -> list[ExperimentOut]:
    """Newest first. The trials are also in the platform tables, so this works without MLflow."""
    runs = {r.id: r for r in run_list(db, project_id)}
    trials, results = defaultdict(list), defaultdict(dict)
    for trial in db.scalars(select(Trial).where(Trial.run_id.in_(runs)).order_by(Trial.created_at, Trial.name)):
        trials[trial.run_id].append(trial)
    for stage in db.scalars(select(StageExecution).where(StageExecution.run_id.in_(trials), StageExecution.stage_key.in_(("train", "measure")))):
        results[stage.run_id][stage.stage_key] = stage.result or {}
    metrics = {p.run_id: p.graph["goal"]["metric"] for p in db.scalars(
        select(Plan).where(Plan.run_id.in_(trials)).order_by(Plan.version)) if "goal" in p.graph}
    found = []
    for run_id in (r for r in runs if r in trials):
        best = results[run_id].get("train", {}).get("best_trial")
        found.append(ExperimentOut(
            run_id=run_id, request=runs[run_id].request, created_at=runs[run_id].created_at, trigger=runs[run_id].trigger, metric=metrics.get(run_id, ""),
            test_scores=results[run_id].get("measure", {}).get("scores"),
            trials=[TrialOut(name=t.name, algorithm=t.algorithm, params=t.params, scores=t.scores, chosen=t.name == best,
                             mlflow_url=_mlflow(settings, t.tracking_ref)) for t in trials[run_id]]))
    return found


def _mlflow(settings: Settings, ref: str) -> str:
    experiment, run = ref.split("/", 1)
    return f"{settings.mlflow_url}/#/experiments/{experiment}/runs/{run}"


def models(settings: Settings, db: Session, project_id: UUID) -> list[ModelOut]:
    rows = db.scalars(select(ModelVersion).where(ModelVersion.project_id == project_id)
                      .order_by(ModelVersion.mlflow_model, ModelVersion.version.desc())).all()
    found = []
    for v in rows:
        earlier = any(o.mlflow_model == v.mlflow_model and o.status == "archived" and o.deployed_at and v.deployed_at
                      and o.deployed_at < v.deployed_at for o in rows)
        url, body = example(settings, v.bundle)
        found.append(ModelOut(
            id=v.id, run_id=v.run_id, model=v.mlflow_model, version=v.version, status=v.status, problem=v.bundle["problem"],
            target=v.bundle["target"], metric=v.bundle["metric"], metrics=v.metrics, labels=v.bundle["labels"],
            features=[c["name"] for c in v.bundle["signature"]], approved_by=v.approved_by, created_at=v.created_at,
            deployed_at=v.deployed_at, can_roll_back=v.status == "champion" and earlier, example_url=url, example_body=body))
    return found


# Monitoring

def monitoring(settings: Settings, db: Session, project_id: UUID, days: int) -> list[MonitoredModel]:
    """`days` is 1, shown by the hour, or more, shown by the day."""
    versions = db.scalars(select(ModelVersion).where(ModelVersion.project_id == project_id, ModelVersion.status == "champion")
                          .order_by(ModelVersion.deployed_at.desc())).all()
    found = []
    for v in versions:
        reports = [ReportOut.model_validate(r) for r in db.scalars(select(MonitorReport).where(
            MonitorReport.model_version_id == v.id).order_by(MonitorReport.ts.desc()).limit(50))]
        latest = {kind: next((r for r in reports if r.kind == kind and "skipped" not in r.payload), None) for kind in ("drift", "performance")}
        wishes = v.monitoring or {}
        found.append(MonitoredModel(
            id=v.id, model=v.mlflow_model, version=v.version, metric=v.bundle["metric"], deployed_at=v.deployed_at,
            check_every_hours=wishes.get("check_every_hours"), drift_share_limit=wishes.get("drift_share"),
            drift=latest["drift"], performance=latest["performance"], history=reports,
            service=_service(settings, db, v.id, days), alarms=_alarms(settings, v.id),
            outcomes=db.scalar(select(func.count()).select_from(GroundTruth).where(GroundTruth.model_version_id == v.id))))
    return found


def _service(settings: Settings, db: Session, version_id: UUID, days: int) -> list[Bucket]:
    now = datetime.now(timezone.utc)
    hour = now.replace(minute=0, second=0, microsecond=0)
    unit, step, count, last = (("hour", timedelta(hours=1), 24, hour) if days == 1 else ("day", timedelta(days=1), days, hour.replace(hour=0)))
    starts = [last - step * i for i in reversed(range(count))]
    start = func.date_trunc(unit, PredictionLog.ts, "UTC").label("start")
    logged = {row.start.astimezone(timezone.utc): row for row in db.execute(select(
        start, func.count().label("n"), func.percentile_cont(0.5).within_group(PredictionLog.latency_ms).label("middle"),
        func.percentile_cont(0.95).within_group(PredictionLog.latency_ms).label("p95"),
    ).where(PredictionLog.model_version_id == version_id, PredictionLog.ts >= starts[0]).group_by(start))}
    errors = _errors(settings, version_id, starts[0], now, step)
    return [Bucket(start=s, predictions=logged[s].n if s in logged else 0, latency_ms=logged[s].middle if s in logged else None,
                   latency_p95_ms=logged[s].p95 if s in logged else None,
                   errors=None if errors is None else round(sum(n for at, n in errors if s <= at < s + step))) for s in starts]


def _errors(settings: Settings, version_id: UUID, start: datetime, now: datetime, step: timedelta) -> list[tuple[datetime, float]] | None:
    """Failed predictions are only counted in CloudWatch. None if AWS cannot be reached."""
    try:
        points = platform_client("cloudwatch", settings).get_metric_statistics(
            Namespace=settings.name(NAMESPACE), MetricName="PredictionErrors", StartTime=start, EndTime=now + timedelta(minutes=1),
            Period=int(step.total_seconds()), Statistics=["Sum"], Dimensions=[{"Name": "ModelVersion", "Value": str(version_id)}])["Datapoints"]
    except AWS_ERRORS:
        return None
    return [(p["Timestamp"], p["Sum"]) for p in points]


def _alarms(settings: Settings, version_id: UUID) -> list[Alarm] | None:
    names = [settings.name(f"{name}-{version_id}") for name in ("DriftShare", "PredictionErrors")]
    try:
        found = platform_client("cloudwatch", settings).describe_alarms(AlarmNames=names)["MetricAlarms"]
    except AWS_ERRORS:
        return None
    return [Alarm(name=a["MetricName"], state=a["StateValue"]) for a in found]


# Settings

def platform(settings: Settings) -> PlatformOut:
    llm = yaml.safe_load(settings.llm_config.read_text(encoding="utf-8"))
    budget, policy = Budget.load(), Policy.load()
    return PlatformOut(
        aws_mode=settings.aws_mode, llm_provider=llm["provider"], llm_model=(llm.get(llm["provider"]) or {}).get("model_id"),
        cost_limit=budget.cost_limit, step_limit=budget.step_limit,
        tools=[ToolRule(name=name, tier=tier, agents=[a for a, tools in policy.agents.items() if name in tools])
               for name, tier in policy.tools.items()],
        data_requirements=DataRequirements.load().model_dump(mode="json"), monitoring=MonitorConfig.load().model_dump(mode="json"),
        mlflow_url=settings.mlflow_url)
