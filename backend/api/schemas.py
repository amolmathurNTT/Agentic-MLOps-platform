"""What the API takes and returns. The TypeScript types of the UI are made from these, see typescript.py."""
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

Text = Annotated[str, Field(min_length=1, max_length=2000)]


class In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class NewRequest(In):
    text: Text


class NewConnector(BaseModel):  # not In: spaces in a password are left alone
    model_config = ConfigDict(extra="forbid")
    impl: str
    config: dict[str, Any]


class NewLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    config: dict[str, Any]


class Decision(In):
    approve: bool
    comment: str = Field(default="", max_length=2000)


class Reply(In):
    text: Text


class Outcome(In):
    entity_id: str = Field(min_length=1, max_length=200)
    actual: str = Field(max_length=200)


class Outcomes(In):
    rows: list[Outcome] = Field(min_length=1, max_length=10_000)


class Problem(BaseModel):
    detail: str  # safe to show to the user


class ProjectOut(Out):
    id: UUID
    name: str


class CatalogOut(Out):
    category: str
    impl: str
    required_permissions: list[str]
    config_schema: dict[str, Any]


class CheckOut(Out):
    permission: str
    allowed: bool
    detail: str


class ConnectorOut(Out):
    id: UUID
    category: str
    impl: str
    status: Literal["connected", "needs_reconnect", "failed"]
    sampling_approved: bool
    checks: list[CheckOut]


class RunCreated(BaseModel):
    run_id: UUID


class RunSummary(BaseModel):
    id: UUID
    request: str
    status: Literal["queued", "clarifying", "discovering", "awaiting_plan_approval", "running", "awaiting_approval", "awaiting_answer",
                    "insufficient_data", "failed", "halted", "cancelled", "completed"]
    trigger: Literal["user", "retrain"]
    current_stage: str | None
    created_at: datetime
    ended_at: datetime | None
    message: str | None
    ended: bool


class PlanStage(BaseModel):
    key: str
    purpose: str
    description: str
    owner: str
    depends_on: list[str]
    settings: dict[str, Any]
    needs_approval: bool


class PlanOut(BaseModel):
    version: int
    goal: dict[str, Any]
    excluded_columns: list[str]
    stages: list[PlanStage]
    rationale: str
    approved_by: str | None
    approved_at: datetime | None


class StageOut(Out):
    stage_key: str
    owner: str
    status: Literal["pending", "running", "succeeded", "failed", "skipped"]
    attempt: int
    result: dict[str, Any] | None
    started_at: datetime | None
    ended_at: datetime | None


class QuestionOut(BaseModel):
    id: UUID
    run_id: UUID
    request: str
    agent: str
    text: str
    asked_at: datetime
    answer: str | None
    answered_by: str | None
    answered_at: datetime | None


class ApprovalOut(BaseModel):
    id: UUID
    run_id: UUID
    request: str
    kind: str
    payload: dict[str, Any]
    requested_at: datetime
    decision: Literal["approved", "rejected"] | None
    decided_by: str | None
    comment: str | None
    decided_at: datetime | None


class Usage(BaseModel):
    agent: str
    tool_calls: int
    tokens_in: int
    tokens_out: int
    cost: float


class RunOut(RunSummary):
    parent_run_id: UUID | None
    budget_limit: float
    budget_used: float
    step_limit: int
    steps_used: int
    plan: PlanOut | None
    stages: list[StageOut]
    questions: list[QuestionOut]
    approvals: list[ApprovalOut]
    usage: list[Usage]


class EventOut(Out):
    id: int
    agent: str
    kind: Literal["thought_summary", "tool_call", "tool_result", "handoff", "error"]
    payload: dict[str, Any]
    tokens_in: int
    tokens_out: int
    cost: float
    ts: datetime


class TrialOut(BaseModel):
    name: str
    algorithm: str
    params: dict[str, Any]
    scores: dict[str, Any]  # metric: {mean, spread}
    chosen: bool
    mlflow_url: str


class ExperimentOut(BaseModel):
    run_id: UUID
    request: str
    created_at: datetime
    trigger: Literal["user", "retrain"]
    metric: str
    trials: list[TrialOut]
    test_scores: dict[str, Any] | None  # candidate, champion and baseline, on the rows kept aside


class ModelOut(BaseModel):
    id: UUID
    run_id: UUID | None
    model: str
    version: int
    status: Literal["candidate", "champion", "archived"]
    problem: str
    target: str
    metric: str
    metrics: dict[str, Any]
    labels: list[str]
    features: list[str]
    approved_by: str | None
    created_at: datetime
    deployed_at: datetime | None
    can_roll_back: bool
    example_url: str
    example_body: dict[str, Any]


class ReportOut(Out):
    id: UUID
    kind: Literal["drift", "performance"]
    payload: dict[str, Any]
    breached: bool
    ts: datetime


class Bucket(BaseModel):
    start: datetime
    predictions: int
    latency_ms: float | None  # the middle value
    latency_p95_ms: float | None
    errors: int | None        # not known while AWS cannot be reached


class Alarm(BaseModel):
    name: str
    state: str


class MonitoredModel(BaseModel):
    id: UUID
    model: str
    version: int
    metric: str
    deployed_at: datetime | None
    check_every_hours: int | None  # empty while the checks are not set up yet
    drift_share_limit: float | None
    drift: ReportOut | None        # the latest one that measured something
    performance: ReportOut | None
    history: list[ReportOut]
    service: list[Bucket]
    alarms: list[Alarm] | None
    outcomes: int


class RolledBack(BaseModel):
    model: str
    version: int
    warning: str | None


class Saved(BaseModel):
    rows: int


class Service(BaseModel):
    name: str
    ok: bool
    detail: str


class ToolRule(BaseModel):
    name: str
    tier: str
    agents: list[str]


class PlatformOut(BaseModel):
    aws_mode: Literal["emulator", "aws"]
    llm_provider: str
    llm_model: str | None
    cost_limit: float
    step_limit: int
    tools: list[ToolRule]
    data_requirements: dict[str, Any]
    monitoring: dict[str, Any]
    mlflow_url: str
