"""Questions for the user, and what happens when they answer."""
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from backend.db.models import AgentTask, Approval, Connector, Plan, Question, Run, StageExecution

from . import audit

ENDED = ("completed", "failed", "cancelled", "insufficient_data")
STOPPED = (*ENDED, "halted")
HALTS = ("budget", "stage_failed", "worker_error")  # yes continues the run, no cancels it
WAITING = ("awaiting_approval", "awaiting_plan_approval", "awaiting_answer")
MAX_QUESTIONS = 6  # per run
MAX_PLANS = 5      # versions of the plan per run


class ApprovalError(Exception):
    """The answer cannot be accepted. The message is safe to show to the user."""


def lock_run(db: Session, run_id: UUID) -> Run:
    """Load a run and keep others from changing it until the transaction ends."""
    return db.scalars(select(Run).where(Run.id == run_id).with_for_update().execution_options(populate_existing=True)).one()


def latest(db: Session, run: Run, kind: str, payload: dict) -> Approval | None:
    """The newest approval in this run for exactly this payload."""
    return db.scalar(select(Approval).where(
        Approval.run_id == run.id, Approval.kind == kind, Approval.requested_payload == audit.clean(payload),
    ).order_by(Approval.decision.is_(None).desc(), Approval.requested_at.desc()).limit(1))


def request(db: Session, run: Run, kind: str, payload: dict[str, Any]) -> Approval:
    """Ask the user. Asking again while the question is open returns the same approval. `run` must be locked."""
    existing = latest(db, run, kind, payload)
    if existing is not None and existing.decision is None:
        return existing
    approval = Approval(run_id=run.id, kind=kind, requested_payload=audit.clean(payload))
    db.add(approval)
    if run.status not in STOPPED:
        run.status = "awaiting_plan_approval" if kind == "plan" else "awaiting_approval"
    db.flush()
    return approval


def halt(db: Session, run: Run, kind: str, payload: dict[str, Any]) -> None:
    """Stop the run and ask whether to continue. One open question per kind. `run` must be locked."""
    if run.status in ENDED:
        return
    run.status = "halted"
    audit.record(db, "platform", "run.halted", kind, run_id=run.id, **payload)
    if db.scalar(select(Approval.id).where(
            Approval.run_id == run.id, Approval.kind == kind, Approval.decision.is_(None))) is None:
        request(db, run, kind, payload)


def request_plan(db: Session, run: Run, plan: Plan) -> Approval:
    return request(db, run, "plan", {"plan_id": plan.id, "version": plan.version, "graph": plan.graph})


def pending(db: Session) -> list[Approval]:
    return list(db.scalars(select(Approval).join(Run).where(
        Approval.decision.is_(None), Run.status.not_in(ENDED)).order_by(Approval.requested_at)))


def decide(db: Session, approval_id: UUID, approve: bool, user: str, comment: str = "") -> Approval:
    """Record the user's answer and apply it. Only the API calls this. It is never offered as a tool.

    Rejecting a plan with a comment asks for a new version. Without one it cancels the run.
    """
    comment = audit.clean(comment).strip()
    if len(comment) > 2000:
        raise ApprovalError("A comment can have at most 2000 characters.")
    approval = db.get(Approval, approval_id)
    if approval is None:
        raise ApprovalError("There is no such approval.")
    run = lock_run(db, approval.run_id)
    db.refresh(approval)  # someone else may have answered while we waited for the lock
    if approval.decision is not None:
        raise ApprovalError(f"This was already {approval.decision}.")
    if run.status in ENDED:
        raise ApprovalError(f"The run is already {run.status}.")
    if approval.kind == "plan" and approve:
        _approve_plan(db, run, approval, user)
    approval.comment = comment or None
    _close(db, approval, approve, f"user:{user}")
    if approval.kind == "sampling":  # the latest answer wins, also over a yes given in another run
        db.get_one(Connector, UUID(approval.requested_payload["connector_id"])).sampling_approved = approve
    if approval.kind == "plan" and not approve:
        too_many = approval.requested_payload["version"] >= MAX_PLANS
        if too_many or not comment:
            run.status, run.ended_at = "cancelled", _now()
            run.message = f"{MAX_PLANS} plans were rejected." if too_many else "You rejected the plan."
    if approval.kind in HALTS and not approve:
        run.status, run.ended_at = "cancelled", _now()
    elif approval.kind in HALTS:
        if approval.kind == "budget":
            run.budget_limit = Decimal(approval.requested_payload["new_cost_limit"])
            run.step_limit = approval.requested_payload["new_step_limit"]
        if approval.kind == "stage_failed":
            db.execute(update(AgentTask).where(AgentTask.run_id == run.id, AgentTask.status == "failed").values(
                status="queued", failures=0, heartbeat_at=None))
            db.execute(update(StageExecution).where(StageExecution.run_id == run.id, StageExecution.status == "failed").values(
                status="pending"))
        still_halted = db.scalar(select(Approval.id).where(
            Approval.run_id == run.id, Approval.kind.in_(HALTS), Approval.decision.is_(None)).limit(1))
        if run.status == "halted" and still_halted is None:
            run.status = "queued"
    _resume(db, run)
    return approval


def questions(db: Session, run_id: UUID) -> list[Question]:
    return list(db.scalars(select(Question).where(Question.run_id == run_id).order_by(Question.asked_at, Question.id)))


def ask(db: Session, run: Run, agent: str, texts: list[str]) -> list[Question] | None:
    """Put questions to the user. A question asked before is not asked again. `run` must be locked.

    Returns None if the run has used up its questions.
    """
    texts = list(dict.fromkeys(audit.clean(text).strip() for text in texts))
    known = {q.text: q for q in questions(db, run.id)}
    new = [text for text in texts if text not in known]
    if len(known) + len(new) > MAX_QUESTIONS:
        return None
    for text in new:
        known[text] = Question(run_id=run.id, agent=agent, text=text, asked_at=_now())
        db.add(known[text])
        audit.record(db, f"agent:{agent}", "question.asked", "user", run_id=run.id, question=text)
    asked = [known[text] for text in texts]
    if any(q.answer is None for q in asked) and run.status not in STOPPED:
        run.status = "awaiting_answer"
    db.flush()
    return asked


def answer_question(db: Session, question_id: UUID, text: str, user: str) -> Question:
    """Record the user's reply. Only the API calls this."""
    question = db.get(Question, question_id)
    if question is None:
        raise ApprovalError("There is no such question.")
    text = audit.clean(text).strip()
    if not 0 < len(text) <= 2000:
        raise ApprovalError("An answer needs between 1 and 2000 characters.")
    run = lock_run(db, question.run_id)
    db.refresh(question)
    if question.answer is not None:
        raise ApprovalError("This question was already answered.")
    if run.status in ENDED:
        raise ApprovalError(f"The run is already {run.status}.")
    question.answer, question.answered_by, question.answered_at = text, f"user:{user}", _now()
    audit.record(db, f"user:{user}", "question.answered", "user", run_id=run.id, question=question.text, answer=text)
    db.flush()
    _resume(db, run)
    return question


def withdraw_sampling(db: Session, connector_id: UUID) -> None:
    """Cancel open sampling requests, because the connector may now point at other data."""
    open_requests = select(Approval).where(Approval.kind == "sampling", Approval.decision.is_(None),
                                           Approval.requested_payload["connector_id"].astext == str(connector_id))
    for approval in db.scalars(open_requests).all():
        run = lock_run(db, approval.run_id)
        db.refresh(approval)
        if approval.decision is None:
            _close(db, approval, False, "platform")
            _resume(db, run)


def _approve_plan(db: Session, run: Run, approval: Approval, user: str) -> None:
    plan = db.scalars(select(Plan).where(Plan.run_id == run.id).order_by(Plan.version.desc()).limit(1)).one()
    if str(plan.id) != approval.requested_payload["plan_id"] or plan.graph != approval.requested_payload["graph"]:
        raise ApprovalError("The plan has changed since this was shown. Review the new version.")
    plan.approved_by, plan.approved_at = f"user:{user}", _now()


def _close(db: Session, approval: Approval, approve: bool, actor: str) -> None:
    approval.decision = "approved" if approve else "rejected"
    approval.decided_by, approval.decided_at = actor, _now()
    audit.record(db, actor, f"approval.{approval.decision}", approval.kind,
                 run_id=approval.run_id, approval_id=approval.id, payload=approval.requested_payload, comment=approval.comment)
    db.flush()


def _resume(db: Session, run: Run) -> None:
    """Put the run back in line once nothing is waiting for the user."""
    waiting = db.scalar(select(Approval.id).where(Approval.run_id == run.id, Approval.decision.is_(None)).limit(1))
    unanswered = db.scalar(select(Question.id).where(Question.run_id == run.id, Question.answer.is_(None)).limit(1))
    if run.status in WAITING and waiting is None and unanswered is None:
        run.status = "queued"


def _now() -> datetime:
    return datetime.now(timezone.utc)
