"""Live updates of a run as server-sent events.

`agent` is one agent event, with its number as the event id. Browsers send the last id when they reconnect.
`run` means that something else about the run changed, so it should be loaded again. `end`: nothing more will come.
"""
import asyncio
import time
from collections.abc import AsyncIterator
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from backend.db.models import AgentEvent, Approval, Plan, Question, Run, StageExecution
from backend.guardrails.approvals import ENDED

from .schemas import EventOut

POLL_SECONDS = 0.5
KEEP_ALIVE_SECONDS = 15
BATCH = 500


def _look(sessions: sessionmaker[Session], run_id: UUID, after: int) -> tuple[list[EventOut], tuple, bool]:
    """New events, a fingerprint of everything else, and whether the run is over."""
    with sessions() as db:
        run = db.get_one(Run, run_id)  # first: what happened before the run ended is then in the events below
        events = db.scalars(select(AgentEvent).where(AgentEvent.run_id == run_id, AgentEvent.id > after)
                            .order_by(AgentEvent.id).limit(BATCH)).all()
        stages = db.execute(select(StageExecution.stage_key, StageExecution.status, StageExecution.attempt)
                            .where(StageExecution.run_id == run_id).order_by(StageExecution.stage_key)).all()
        counts = [db.scalar(select(func.count()).select_from(table).where(*where)) for table, *where in (
            (Plan, Plan.run_id == run_id), (Approval, Approval.run_id == run_id),
            (Approval, Approval.run_id == run_id, Approval.decision.is_(None)),
            (Question, Question.run_id == run_id), (Question, Question.run_id == run_id, Question.answer.is_(None)))]
        state = (run.status, run.current_stage, run.steps_used, run.budget_used, tuple(map(tuple, stages)), *counts)
        return [EventOut.model_validate(e) for e in events], state, run.status in ENDED


async def stream(sessions: sessionmaker[Session], run_id: UUID, after: int) -> AsyncIterator[str]:
    known, sent = None, time.monotonic()
    while True:
        events, state, ended = await run_in_threadpool(_look, sessions, run_id, after)
        for event in events:
            after = event.id
            yield f"id: {event.id}\nevent: agent\ndata: {event.model_dump_json()}\n\n"
        if state != known:
            yield "event: run\ndata: {}\n\n"
        if events or state != known:
            known, sent = state, time.monotonic()
        if len(events) == BATCH:  # there may be more
            continue
        if ended:
            yield "event: end\ndata: {}\n\n"
            return
        if time.monotonic() - sent > KEEP_ALIVE_SECONDS:  # so a lost connection is noticed
            sent = time.monotonic()
            yield ": still here\n\n"
        await asyncio.sleep(POLL_SECONDS)
