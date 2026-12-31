"""Starting, answering and cancelling runs. The API will be a thin layer over this."""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from backend.db.models import AgentTask, Approval, Question, Request, Run
from backend.guardrails import approvals, audit
from backend.guardrails.budgets import Budget
from backend.integrations import service
from backend.settings import Settings

from . import jobs

ACTIVE = ("clarifying", "discovering", "running")


def start(settings: Settings, sessions: sessionmaker[Session], project_id: UUID, text: str, user: str,
          budget: Budget | None = None) -> UUID:
    """Raises ConnectorError if no data source is connected. Works while AWS cannot be reached: the run starts later."""
    budget = budget or Budget.load()
    with sessions.begin() as db:
        service.find_data_source(db, project_id)
        request = Request(project_id=project_id, text=text, status="open")
        db.add(request)
        db.flush()
        run = Run(request_id=request.id, started_by=f"user:{user}", budget_limit=budget.cost_limit,
                  step_limit=budget.step_limit)
        db.add(run)
        db.flush()
        audit.record(db, f"user:{user}", "run.started", "run", run_id=run.id)
        run_id = run.id
    jobs.enqueue(settings, sessions, run_id)
    return run_id


def answer(settings: Settings, sessions: sessionmaker[Session], approval_id: UUID, approve: bool, user: str,
           comment: str = "") -> Approval:
    with sessions.begin() as db:
        approval = approvals.decide(db, approval_id, approve, user, comment)
        run_id = approval.run_id
    jobs.enqueue(settings, sessions, run_id)
    return approval


def cancel(sessions: sessionmaker[Session], run_id: UUID, user: str) -> None:
    """Agents notice at their next step."""
    with sessions.begin() as db:
        run = approvals.lock_run(db, run_id)
        if run.status not in approvals.ENDED:
            run.status, run.ended_at = "cancelled", datetime.now(timezone.utc)
            audit.record(db, f"user:{user}", "run.cancelled", "run", run_id=run_id)


def reply(settings: Settings, sessions: sessionmaker[Session], question_id: UUID, text: str, user: str) -> Question:
    """Answer a question from an agent."""
    with sessions.begin() as db:
        question = approvals.answer_question(db, question_id, text, user)
        run_id = question.run_id
    jobs.enqueue(settings, sessions, run_id)
    return question


def is_alive(settings: Settings) -> ColumnElement[bool]:
    """The task was started, or showed a sign of life, recently."""
    return func.coalesce(AgentTask.heartbeat_at > func.now() - timedelta(seconds=settings.stale_seconds), False)


def needs_worker(settings: Settings) -> ColumnElement[bool]:
    """The run can move on, and no agent is working on it."""
    agent_busy = select(AgentTask.id).where(
        AgentTask.run_id == Run.id, AgentTask.status.in_(("queued", "running")), is_alive(settings)).exists()
    return or_(Run.status == "queued", and_(Run.status.in_(ACTIVE), ~agent_busy))
