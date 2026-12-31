"""Platform tables. Postgres is the source of truth: queues and S3 can be rebuilt from here."""
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, MetaData, Numeric, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

RUN_STATUSES = ("queued", "clarifying", "discovering", "awaiting_plan_approval", "running", "awaiting_approval",
                "awaiting_answer",
                "insufficient_data", "failed", "halted", "cancelled", "completed")
STAGE_STATUSES = ("pending", "running", "succeeded", "failed", "skipped")
TASK_STATUSES = ("queued", "running", "succeeded", "failed")
COMMAND_STATUSES = (*TASK_STATUSES, "cancelled")
CONNECTOR_STATUSES = ("connected", "needs_reconnect", "failed")
MODEL_STATUSES = ("candidate", "champion", "archived")

Id = Annotated[uuid.UUID, mapped_column(primary_key=True, default=uuid.uuid4)]
Now = Annotated[datetime, mapped_column(server_default=func.now())]
Json = dict[str, Any]


def one_of(column: str, values: tuple[str, ...]) -> CheckConstraint:
    return CheckConstraint(f"{column} IN ({', '.join(repr(v) for v in values)})", name=column)


def ref(target: str, **options):
    return mapped_column(ForeignKey(target), index=True, **options)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True), Json: JSONB, Decimal: Numeric(12, 6)}
    metadata = MetaData(naming_convention={
        "pk": "pk_%(table_name)s", "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s", "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s"})


class Project(Base):
    __tablename__ = "project"
    id: Mapped[Id]
    name: Mapped[str] = mapped_column(unique=True)
    created_at: Mapped[Now]


class Connector(Base):
    __tablename__ = "connector"
    __table_args__ = (one_of("status", CONNECTOR_STATUSES),)
    id: Mapped[Id]
    project_id: Mapped[uuid.UUID] = ref("project.id")
    category: Mapped[str]
    impl: Mapped[str]
    config_ref: Mapped[str | None]  # name of the secret, never the secret itself
    status: Mapped[str]
    sampling_approved: Mapped[bool] = mapped_column(server_default=text("false"))
    probe_result: Mapped[Json | None]


class Request(Base):
    __tablename__ = "request"
    id: Mapped[Id]
    project_id: Mapped[uuid.UUID] = ref("project.id")
    text: Mapped[str]
    status: Mapped[str]
    created_at: Mapped[Now]


class Run(Base):
    __tablename__ = "run"
    __table_args__ = (one_of("status", RUN_STATUSES), one_of("trigger", ("user", "retrain")))
    id: Mapped[Id]
    request_id: Mapped[uuid.UUID] = ref("request.id")
    started_by: Mapped[str]
    parent_run_id: Mapped[uuid.UUID | None] = ref("run.id")
    trigger: Mapped[str] = mapped_column(server_default="user")
    status: Mapped[str] = mapped_column(server_default="queued", index=True)
    current_stage: Mapped[str | None]
    budget_limit: Mapped[Decimal]
    budget_used: Mapped[Decimal] = mapped_column(server_default="0")
    step_limit: Mapped[int] = mapped_column(server_default="200")
    steps_used: Mapped[int] = mapped_column(server_default="0")
    enqueued_at: Mapped[datetime | None]  # last time a job was queued, so lost jobs can be spotted
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    message: Mapped[str | None]  # why the run ended, for the user


class Plan(Base):
    __tablename__ = "plan"
    __table_args__ = (UniqueConstraint("run_id", "version"),)
    id: Mapped[Id]
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("run.id"))
    version: Mapped[int]
    graph: Mapped[Json]
    approved_by: Mapped[str | None]
    approved_at: Mapped[datetime | None]


class StageExecution(Base):
    __tablename__ = "stage_execution"
    # One row per stage: the idempotency key. Retries raise `attempt` on the same row.
    __table_args__ = (UniqueConstraint("run_id", "stage_key"), one_of("status", STAGE_STATUSES))
    id: Mapped[Id]
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("run.id"))
    stage_key: Mapped[str]
    owner: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="pending")
    attempt: Mapped[int] = mapped_column(server_default="0")
    input_ref: Mapped[str | None]
    output_ref: Mapped[str | None]
    result: Mapped[Json | None]
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]


class AgentTask(Base):
    __tablename__ = "agent_task"
    __table_args__ = (UniqueConstraint("run_id", "stage_key"), one_of("status", TASK_STATUSES))
    id: Mapped[Id]
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("run.id"))
    stage_key: Mapped[str]
    agent: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="queued", index=True)
    input: Mapped[Json]
    result: Mapped[Json | None]
    heartbeat_at: Mapped[datetime | None]  # empty when nobody is working on it
    attempt: Mapped[int] = mapped_column(server_default="0")   # goes up each time an agent takes the task
    failures: Mapped[int] = mapped_column(server_default="0")
    error: Mapped[str | None]  # the last failure, shown to the next attempt
    prompt: Mapped[str | None]  # name, version and digest of the prompt that the latest attempt used


class AgentCommand(Base):
    """Work that an agent asked for and the worker does, see runtime/commands.py."""
    __tablename__ = "agent_command"
    __table_args__ = (one_of("status", COMMAND_STATUSES), Index(
        "uq_agent_command_open", "run_id", "digest", unique=True, postgresql_where=text("status IN ('queued', 'running')")))
    id: Mapped[Id]
    run_id: Mapped[uuid.UUID] = ref("run.id")
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_task.id"))
    task_attempt: Mapped[int]  # the attempt that waits for it. If that one is replaced, nobody needs the result
    name: Mapped[str]
    args: Mapped[Json]
    digest: Mapped[str]        # of name and args, so the same work is never under way twice
    status: Mapped[str] = mapped_column(server_default="queued")
    attempt: Mapped[int] = mapped_column(server_default="0")  # goes up each time a worker takes it
    result: Mapped[Json | None]                               # erased once the agent has it: it may hold real rows
    error: Mapped[str | None]  # safe to show to the agent. Empty for an internal error, which is in the worker's log
    heartbeat_at: Mapped[datetime | None]
    created_at: Mapped[Now]
    ended_at: Mapped[datetime | None]


class AgentEvent(Base):
    __tablename__ = "agent_event"
    __table_args__ = (
        one_of("kind", ("thought_summary", "tool_call", "tool_result", "handoff", "error")), Index(None, "run_id", "id"))
    id: Mapped[int] = mapped_column(primary_key=True)  # increasing, so the UI can ask for "events after"
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("run.id"))
    agent: Mapped[str]
    kind: Mapped[str]
    payload: Mapped[Json]
    tokens_in: Mapped[int] = mapped_column(server_default="0")
    tokens_out: Mapped[int] = mapped_column(server_default="0")
    cost: Mapped[Decimal] = mapped_column(server_default="0")
    ts: Mapped[Now]


class Approval(Base):
    __tablename__ = "approval"
    __table_args__ = (one_of("decision", ("approved", "rejected")),)
    id: Mapped[Id]
    run_id: Mapped[uuid.UUID] = ref("run.id")
    kind: Mapped[str]
    requested_payload: Mapped[Json]
    requested_at: Mapped[Now]
    decision: Mapped[str | None]  # empty while pending
    decided_by: Mapped[str | None]
    comment: Mapped[str | None]
    decided_at: Mapped[datetime | None]


class Question(Base):
    __tablename__ = "question"
    __table_args__ = (UniqueConstraint("run_id", "text"),)
    id: Mapped[Id]
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("run.id"))
    agent: Mapped[str]
    text: Mapped[str]
    asked_at: Mapped[Now]
    answer: Mapped[str | None]  # empty while waiting
    answered_by: Mapped[str | None]
    answered_at: Mapped[datetime | None]


class Artifact(Base):
    __tablename__ = "artifact"
    __table_args__ = (one_of("kind", ("dataset", "model", "report")),)
    id: Mapped[Id]
    run_id: Mapped[uuid.UUID] = ref("run.id")
    kind: Mapped[str]
    uri: Mapped[str]
    hash: Mapped[str]
    mirrored_at: Mapped[datetime | None]


class Trial(Base):
    """One algorithm with one set of settings, trained and scored. The model itself is in MLflow."""
    __tablename__ = "trial"
    __table_args__ = (UniqueConstraint("run_id", "name"), UniqueConstraint("run_id", "digest"))
    id: Mapped[Id]
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("run.id"))
    name: Mapped[str]    # for example linear-1
    digest: Mapped[str]  # of everything that decides the outcome, so the same trial is never run twice
    algorithm: Mapped[str]
    params: Mapped[Json]
    scores: Mapped[Json]
    threshold: Mapped[float | None]
    tracking_ref: Mapped[str]
    created_at: Mapped[Now]


class ModelVersion(Base):
    __tablename__ = "model_version"
    __table_args__ = (
        UniqueConstraint("mlflow_model", "version"), one_of("status", MODEL_STATUSES),
        Index("uq_model_version_champion", "mlflow_model", unique=True, postgresql_where=text("status = 'champion'")))
    id: Mapped[Id]
    project_id: Mapped[uuid.UUID] = ref("project.id")
    mlflow_model: Mapped[str]
    version: Mapped[int]
    status: Mapped[str] = mapped_column(server_default="candidate")
    metrics: Mapped[Json]
    approved_by: Mapped[str | None]
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("run.id"), unique=True)
    trial_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("trial.id"))
    bundle: Mapped[Json] = mapped_column(server_default="{}")   # what is needed to use the model, see runtime/lab.py
    monitoring: Mapped[Json | None]                             # settings of the drift checks, once set up
    created_at: Mapped[Now]
    deployed_at: Mapped[datetime | None]


class PredictionLog(Base):
    __tablename__ = "prediction_log"
    __table_args__ = (Index(None, "model_version_id", "ts"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    model_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("model_version.id"))
    entity_id: Mapped[str]
    features: Mapped[Json]
    prediction: Mapped[float]
    latency_ms: Mapped[float]
    ts: Mapped[Now]


class GroundTruth(Base):
    __tablename__ = "ground_truth"
    model_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("model_version.id"), primary_key=True)
    entity_id: Mapped[str] = mapped_column(primary_key=True)
    actual: Mapped[float]
    observed_at: Mapped[datetime]


class MonitorReport(Base):
    __tablename__ = "monitor_report"
    __table_args__ = (one_of("kind", ("drift", "performance")),)
    id: Mapped[Id]
    model_version_id: Mapped[uuid.UUID] = ref("model_version.id")
    kind: Mapped[str]
    payload: Mapped[Json]
    breached: Mapped[bool]
    ts: Mapped[Now]


class AuditLog(Base):
    __tablename__ = "audit_log"  # a trigger in the first migration rejects changes to existing rows
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[Now]
    actor: Mapped[str]
    action: Mapped[str]
    target: Mapped[str]
    detail: Mapped[Json]
