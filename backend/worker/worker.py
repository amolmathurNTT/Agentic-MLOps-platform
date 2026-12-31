"""Moves runs forward. It never thinks for an agent: it starts agent tasks and comes back when they finish.

It also does the heavy work that agents ask for, because only the worker may start containers.
"""
import logging
import threading
from collections.abc import Callable
from contextlib import contextmanager
from datetime import timedelta
from uuid import UUID

from sqlalchemy import Engine, func, or_, select, text
from sqlalchemy.orm import sessionmaker

from backend.aws.clients import platform_client
from backend.db.engine import checkpoints
from backend.db.models import Run
from backend.guardrails.approvals import halt, lock_run
from backend.runtime import jobs
from backend.runtime.agent_runner import AgentRunner
from backend.runtime.commands import QUEUE as COMMAND_QUEUE, CommandRunner
from backend.runtime.graph import RunGraph
from backend.runtime.lab import Lab
from backend.runtime.monitoring import QUEUE as MONITOR_QUEUE, Monitoring, read_message
from backend.runtime.runs import needs_worker
from backend.settings import Settings

log = logging.getLogger(__name__)
VISIBILITY = 120  # seconds until SQS hands a job to someone else, extended while we work
RECONCILE_EVERY = 60


class Worker:
    def __init__(self, settings: Settings, engine: Engine, runner: AgentRunner):
        self._settings, self._engine = settings, engine
        self._sessions = sessionmaker(engine, expire_on_commit=False)
        self._graph = RunGraph(settings, self._sessions, runner)
        self.commands = CommandRunner(settings, self._sessions, lambda stopped: Lab(settings, self._sessions, stopped=stopped))
        self.monitoring = Monitoring(settings, self._sessions, Lab(settings, self._sessions))

    def run_forever(self, stop: threading.Event) -> None:
        threading.Thread(target=self._reconcile_forever, args=[stop], daemon=True).start()
        for poll in (self.poll_monitor, self.poll_commands):
            threading.Thread(target=self._poll_forever, args=[stop, poll], daemon=True).start()
        self._poll_forever(stop, self.poll)

    def _poll_forever(self, stop: threading.Event, poll: Callable[..., bool]) -> None:
        while not stop.is_set():
            try:
                poll(wait=10)
            except Exception as error:  # for example the emulator is restarting
                log.warning("cannot reach the queue, trying again: %s", error)
                stop.wait(3)

    def _reconcile_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.reconcile()
            except Exception as error:
                log.warning("reconcile failed, trying again: %s", error)
            stop.wait(min(RECONCILE_EVERY, self._settings.stale_seconds))

    # Jobs

    def poll(self, wait: int = 0) -> bool:
        """Handle one job of a run. Returns False if there was none."""
        return self._take(jobs.QUEUE, _as_id, self.advance, wait)

    def poll_monitor(self, wait: int = 0) -> bool:
        """Check one deployed model. Returns False if none was due."""
        return self._take(MONITOR_QUEUE, read_message, self.monitoring.check, wait)

    def poll_commands(self, wait: int = 0) -> bool:
        """Do what the agents of one run asked for. Returns False if there was nothing."""
        return self._take(COMMAND_QUEUE, _as_id, self.commands.work, wait)

    def _take(self, queue: str, read: Callable[[str], UUID | None], work: Callable[[UUID], object], wait: int) -> bool:
        sqs = platform_client("sqs", self._settings)  # new each time: its login changes when the emulator restarts
        url = sqs.get_queue_url(QueueName=self._settings.name(queue))["QueueUrl"]
        messages = sqs.receive_message(QueueUrl=url, WaitTimeSeconds=wait, VisibilityTimeout=VISIBILITY).get("Messages")
        if not messages:
            return False
        receipt = {"QueueUrl": url, "ReceiptHandle": messages[0]["ReceiptHandle"]}
        subject = read(messages[0]["Body"])
        if subject is None:
            log.error("ignoring a message on %s that names no run or model", queue)
            sqs.delete_message(**receipt)
            return True
        try:
            with self._keep_hidden(sqs, receipt):
                work(subject)
        except Exception:  # SQS delivers it again, and moves it to the dead-letter queue after three tries
            log.exception("%s: %s could not be handled", queue, subject)
            sqs.change_message_visibility(**receipt, VisibilityTimeout=self._settings.retry_delay_seconds)
        else:
            sqs.delete_message(**receipt)
        return True

    @contextmanager
    def _keep_hidden(self, sqs, receipt):
        done = threading.Event()

        def extend():
            while not done.wait(VISIBILITY / 3):
                try:
                    sqs.change_message_visibility(**receipt, VisibilityTimeout=VISIBILITY)
                except Exception as error:  # worst case it is delivered twice, which the run lock handles
                    log.warning("could not extend a job: %s", error)
        threading.Thread(target=extend, daemon=True).start()
        try:
            yield
        finally:
            done.set()

    # Runs

    def advance(self, run_id: UUID) -> None:
        """Move a run as far as it can go now. Safe to call at any time, for any run, any number of times."""
        for _ in range(20):
            if not self._needs_worker(run_id):
                return
            with self._run_lock(run_id) as mine:
                if not mine:
                    return  # the other worker checks again after letting go, so nothing is missed
                if self._needs_worker(run_id):
                    self._invoke(run_id)
            # An agent may have finished while we held the lock, and its job was then dropped. So look again.
        raise RuntimeError("the run keeps asking for work without moving on")

    def _invoke(self, run_id: UUID) -> None:
        with self._sessions.begin() as db:
            run = lock_run(db, run_id)
            run.started_at = run.started_at or func.now()
        config = {"configurable": {"thread_id": str(run_id)}, "recursion_limit": 100}
        with checkpoints(self._settings) as saver:
            is_new = saver.get_tuple(config) is None
            state = {"run_id": str(run_id), "stage_results": {}} if is_new else None
            self._graph.compile(saver).invoke(state, config, durability="sync")

    def _needs_worker(self, run_id: UUID) -> bool:
        with self._sessions() as db:
            return db.scalar(select(Run.id).where(Run.id == run_id, needs_worker(self._settings))) is not None

    @contextmanager
    def _run_lock(self, run_id: UUID):
        """One worker per run. Postgres frees the lock by itself if this process dies."""
        with self._engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            key = {"key": str(run_id)}
            mine = connection.scalar(text("SELECT pg_try_advisory_lock(hashtextextended(:key, 0))"), key)
            try:
                yield mine
            finally:
                if mine:
                    connection.execute(text("SELECT pg_advisory_unlock(hashtextextended(:key, 0))"), key)

    # Recovery

    def reconcile(self) -> None:
        """Find runs that were left behind: lost jobs, dead agents, and jobs that failed three times."""
        self._halt_failed_jobs()
        self.commands.reconcile()
        with self._sessions() as db:
            quiet = func.now() - timedelta(seconds=self._settings.stale_seconds)
            left_behind = db.scalars(select(Run.id).where(
                needs_worker(self._settings), or_(Run.enqueued_at.is_(None), Run.enqueued_at < quiet))).all()
        for run_id in left_behind:
            log.info("queueing run %s again", run_id)
            jobs.enqueue(self._settings, self._sessions, run_id)

    def _halt_failed_jobs(self) -> None:
        sqs = platform_client("sqs", self._settings)
        url = sqs.get_queue_url(QueueName=self._settings.name(f"{jobs.QUEUE}-dlq"))["QueueUrl"]
        while messages := sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10).get("Messages"):
            for message in messages:
                with self._sessions.begin() as db:
                    exists = db.get(Run, UUID(message["Body"])) is not None  # a demo reset may have erased it
                    if exists and (run := lock_run(db, UUID(message["Body"]))).status != "halted":
                        halt(db, run, "worker_error", {"error": "The platform failed three times to continue this run."})
                sqs.delete_message(QueueUrl=url, ReceiptHandle=message["ReceiptHandle"])


def _as_id(body: str) -> UUID | None:
    try:
        return UUID(body)
    except ValueError:
        return None
