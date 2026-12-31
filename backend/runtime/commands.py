"""Work that agents ask for and the worker does (Command pattern).

The agent service saves a command and waits. The worker runs it in the sandbox. So the agent service needs no control
over containers. Postgres holds the commands; the queue only says "this run has some".
"""
import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING, NamedTuple
from uuid import UUID

from sqlalchemy import func, null, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from backend.agents.base import Bench
from backend.agents.registry import JOBS, make
from backend.db.models import AgentCommand, AgentTask, Request, Run
from backend.guardrails import audit
from backend.guardrails.approvals import STOPPED, lock_run
from backend.integrations import service
from backend.integrations.base import ConnectorError
from backend.settings import Settings

from . import jobs
from .records import Records

if TYPE_CHECKING:  # the agent service uses this module too, and must not load what starts containers
    from .lab import Lab

log = logging.getLogger(__name__)
QUEUE = "sandbox-commands"
OPEN = ("queued", "running")
MAX_ATTEMPTS = 3   # a command that takes the worker down with it is not tried forever
POLL_SECONDS = 0.2
CHECK_SECONDS = 1  # between looks at whether the task may still go on


class Interrupted(Exception):
    """The agent's task may not go on. Ends the wait for a command, and is never shown to the agent as a result."""


class Commands:
    """The agent's side: hands over a command and waits for the result."""

    def __init__(self, settings: Settings, sessions: sessionmaker[Session], run_id: UUID, task_id: UUID, attempt: int,
                 check: Callable[[], None]):
        """`check` raises Interrupted if the task may not go on."""
        self._settings, self._sessions, self._run = settings, sessions, run_id
        self._task, self._attempt, self._check = task_id, attempt, check

    def do(self, name: str, /, **args) -> dict:
        """Raises ConnectorError with a message that is safe to show to an agent."""
        command = make(name, args)
        if not command.in_sandbox:
            return command.run(Bench(Records(self._sessions), self._run)).model_dump(mode="json")
        while True:
            done = self._wait(self._save(name, audit.clean(command.model_dump(mode="json"))))
            if done.status == "failed" and done.error is None:
                raise RuntimeError(f"'{name}' failed because of an internal error. See the log of the worker.")
            if done.status == "failed":
                raise ConnectorError(done.error)
            if done.status == "succeeded" and done.result is not None:
                return done.result
            self._check()  # cancelled, or erased because we were away for long. If the task may go on, ask again

    def _save(self, name: str, args: dict) -> UUID:
        digest = hashlib.sha256(json.dumps([name, args], sort_keys=True).encode()).hexdigest()
        with self._sessions.begin() as db:
            lock_run(db, self._run)
            row = db.scalar(select(AgentCommand).where(
                AgentCommand.run_id == self._run, AgentCommand.digest == digest, AgentCommand.status.in_(OPEN)))
            if row is None:
                row = AgentCommand(run_id=self._run, name=name, args=args, digest=digest)
                db.add(row)
            # An earlier attempt of the task may have asked for the same. Then we take over the work that is under way.
            row.task_id, row.task_attempt = self._task, self._attempt
            db.flush()
            command_id = row.id
        jobs.send(self._settings, QUEUE, self._run)
        return command_id

    def _wait(self, command_id: UUID) -> AgentCommand:
        next_check = 0.0
        while True:
            if time.monotonic() >= next_check:
                self._check()
                next_check = time.monotonic() + CHECK_SECONDS
            with self._sessions.begin() as db:
                row = db.get_one(AgentCommand, command_id)
                if row.status not in OPEN:
                    db.expunge(row)
                    # The result may hold real rows, so it is not kept once the agent has it.
                    db.execute(update(AgentCommand).where(AgentCommand.id == command_id, AgentCommand.task_attempt == self._attempt)
                               .values(result=null()))
                    return row
            time.sleep(POLL_SECONDS)


class _Taken(NamedTuple):
    id: UUID
    attempt: int
    name: str
    args: dict
    stage: str
    show_output: bool


class CommandRunner:
    """The worker's side: carries commands out, one at a time for each run."""

    def __init__(self, settings: Settings, sessions: sessionmaker[Session], lab: "Callable[[threading.Event], Lab]"):
        """`lab` makes a Lab whose programs end when the event is set."""
        self._settings, self._sessions, self._lab = settings, sessions, lab

    def work(self, run_id: UUID) -> None:
        """Do what this run is waiting for. Safe to call at any time, for any run, any number of times."""
        while taken := self._take(run_id):
            self._carry_out(taken)

    def _take(self, run_id: UUID) -> _Taken | None:
        with self._sessions.begin() as db:
            waiting = select(AgentCommand).where(AgentCommand.run_id == run_id, AgentCommand.status.in_(OPEN))
            if db.scalar(waiting.limit(1)) is None:
                return None
            run = lock_run(db, run_id)
            rows = db.scalars(waiting.order_by(AgentCommand.created_at, AgentCommand.id)
                              .execution_options(populate_existing=True)).all()
            now = db.scalar(select(func.clock_timestamp()))
            if any(row.status == "running" and row.heartbeat_at > now - self._stale for row in rows):
                return None  # whoever is working on it looks again afterwards
            for row in rows:
                task = db.get_one(AgentTask, row.task_id)
                if not _wanted(run, task, row):
                    _end(row, "cancelled")
                elif row.attempt >= MAX_ATTEMPTS:
                    log.error("command %s (%s) was given up after %s attempts", row.id, row.name, row.attempt)
                    _end(row, "failed", f"'{row.name}' stopped the platform's worker {row.attempt} times. Try something smaller.")
                else:
                    row.status, row.attempt, row.heartbeat_at = "running", row.attempt + 1, func.clock_timestamp()
                    project = db.get_one(Request, run.request_id).project_id
                    return _Taken(row.id, row.attempt, row.name, row.args, task.stage_key,
                                  service.find_data_source(db, project).sampling_approved)
        return None

    def _carry_out(self, taken: _Taken) -> None:
        done, stopped = threading.Event(), threading.Event()
        threading.Thread(target=self._beat, args=[taken, done, stopped], daemon=True).start()
        status, result, error = "failed", None, None
        try:
            # Checked here too, so that the worker does not depend on the agent service for it.
            if taken.name not in JOBS[taken.stage].tools:
                raise ConnectorError(f"'{taken.name}' is not available in this stage.")
            with self._sessions() as db:
                run_id = db.get_one(AgentCommand, taken.id).run_id
            made = make(taken.name, taken.args).run(Bench(self._lab(stopped), run_id, taken.show_output))
            status, result = "succeeded", audit.clean(made.model_dump(mode="json"))
        except ConnectorError as problem:
            error = audit.clean(str(problem))
        except Exception:  # details could hold internal information, so they go to the log only
            log.exception("command %s (%s) failed", taken.id, taken.name)
        finally:
            done.set()
        if stopped.is_set():
            status, result, error = "cancelled", None, None
        with self._sessions.begin() as db:
            row = db.scalar(select(AgentCommand).where(
                AgentCommand.id == taken.id, AgentCommand.attempt == taken.attempt, AgentCommand.status == "running").with_for_update())
            if row is not None:  # otherwise someone took over because we seemed to have stopped
                _end(row, status, error, result)

    def _beat(self, taken: _Taken, done: threading.Event, stopped: threading.Event) -> None:
        """Shows that we are at work, and stops the program when nobody needs its result any more."""
        while not done.wait(self._settings.heartbeat_seconds):
            try:
                with self._sessions.begin() as db:
                    row = db.scalar(select(AgentCommand).where(AgentCommand.id == taken.id).with_for_update())
                    mine = row is not None and row.attempt == taken.attempt and row.status == "running"
                    if not mine or not _wanted(db.get_one(Run, row.run_id), db.get_one(AgentTask, row.task_id), row):
                        stopped.set()
                        return
                    row.heartbeat_at = func.clock_timestamp()
            except Exception as error:
                log.warning("heartbeat of a command failed: %s", error)

    # Recovery

    def reconcile(self) -> None:
        """Find commands whose message or worker was lost, and erase results that nobody came for."""
        quiet = func.now() - self._stale
        with self._sessions.begin() as db:
            left_behind = db.scalars(select(AgentCommand.run_id).distinct().where(
                AgentCommand.status.in_(OPEN), func.coalesce(AgentCommand.heartbeat_at, AgentCommand.created_at) < quiet)).all()
            db.execute(update(AgentCommand).where(AgentCommand.result.is_not(None), or_(
                AgentCommand.ended_at < quiet, AgentCommand.ended_at.is_(None))).values(result=null()))
        for run_id in left_behind:
            log.info("queueing the commands of run %s again", run_id)
            jobs.send(self._settings, QUEUE, run_id)

    @property
    def _stale(self) -> timedelta:
        return timedelta(seconds=self._settings.stale_seconds)


def _wanted(run: Run, task: AgentTask, row: AgentCommand) -> bool:
    return run.status not in STOPPED and task.status == "running" and task.attempt == row.task_attempt


def _end(row: AgentCommand, status: str, error: str | None = None, result: dict | None = None) -> None:
    row.status, row.error, row.result, row.ended_at = status, error, null() if result is None else result, func.clock_timestamp()
