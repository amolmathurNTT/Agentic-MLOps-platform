"""Work that agents ask for and the worker does: what happens when one of the two stops, is late, or asks for too much."""
import threading
import time

import pytest
from running import GOAL, free_port, get_run, get_task, plan_draft, process, tool, wait_until, write_script
from sqlalchemy import func, select, text, update
from test_build import approve
from test_stages import OK, SCRIPT

from backend.aws.clients import platform_client
from backend.db.models import AgentCommand, AgentTask, StageExecution
from backend.integrations.base import ConnectorError
from backend.runtime import runs
from backend.runtime.commands import MAX_ATTEMPTS, CommandRunner, Commands, Interrupted
from backend.runtime.lab import Lab


class Office:
    """A task that is at work on the stage `validate`, and a worker whose Lab is scripted."""

    def __init__(self, world):
        self.env, self.sessions, self.worker = world.env, world.sessions, world.worker
        self.run_id, self.started, self.report = world.start(goal=GOAL), 0, lambda stopped: {"rows": 5}
        with self.sessions.begin() as db:
            task = AgentTask(run_id=self.run_id, stage_key="validate", agent="discovery", status="running", attempt=1, input={})
            db.add(task)
            db.flush()
            self.task_id = task.id
        self.runner = self.new_runner()
        self.worker.commands = self.runner

    def new_runner(self):
        office = self

        class FakeLab:
            def __init__(self, stopped):
                self.stopped = stopped

            def validate(self, run_id):
                office.started += 1
                return office.report(self.stopped)
        return CommandRunner(self.env, self.sessions, FakeLab)

    def commands(self, attempt=1):
        def check():
            with self.sessions() as db:
                if db.get_one(AgentTask, self.task_id).attempt != attempt or get_run(self.sessions, self.run_id).status == "cancelled":
                    raise Interrupted
        return Commands(self.env, self.sessions, self.run_id, self.task_id, attempt, check)

    def ask(self, attempt=1):
        """Like an agent: waits in the background. Returns where the outcome will be."""
        outcome = []

        def wait():
            try:
                outcome.append(self.commands(attempt).do("validate"))
            except Exception as error:
                outcome.append(error)
        before = len(self.rows())
        threading.Thread(target=wait, daemon=True).start()
        if attempt == 1:
            wait_until(lambda: len(self.rows()) > before)
        else:
            wait_until(lambda: self.rows()[0].task_attempt == attempt)
        return outcome

    def rows(self):
        with self.sessions() as db:
            return db.scalars(select(AgentCommand).where(AgentCommand.run_id == self.run_id).order_by(AgentCommand.created_at)).all()

    def change(self, **values):
        with self.sessions.begin() as db:
            db.execute(update(AgentCommand).where(AgentCommand.run_id == self.run_id).values(**values))

    def replace_task(self):
        with self.sessions.begin() as db:
            db.execute(update(AgentTask).where(AgentTask.id == self.task_id).values(attempt=2))


LONG_AGO = text("now() - interval '1 hour'")


@pytest.fixture
def office(world):
    return Office(world)


# The normal path

def test_the_worker_does_it_and_the_result_is_not_kept(office):
    outcome = office.ask()
    assert office.rows()[0].status == "queued" and office.started == 0
    assert office.worker.poll_commands(wait=10)  # the message arrives through the queue, shortly after the command was saved
    assert wait_until(lambda: outcome) == [{"report": {"rows": 5}}]
    [row] = office.rows()
    assert (row.status, row.attempt, row.result, row.error) == ("succeeded", 1, None, None)
    assert office.started == 1 and not office.worker.poll_commands()


@pytest.mark.parametrize("error, kind, message", [
    (ConnectorError("The file is gone."), ConnectorError, "The file is gone."),
    (ValueError("password=secret"), RuntimeError, "'validate' failed because of an internal error. See the log of the worker.")])
def test_errors_reach_the_agent_without_internal_details(office, error, kind, message):
    def fails(stopped):
        raise error
    office.report, outcome = fails, office.ask()
    office.runner.work(office.run_id)
    [got] = wait_until(lambda: outcome)
    assert type(got) is kind and str(got) == message and "secret" not in str(office.rows()[0].error)


def test_wrong_arguments_and_unknown_tools_never_reach_the_worker(office):
    for name, args in (("validate", {"x": 1}), ("run_code", {"code": ""}), ("rm", {})):
        with pytest.raises(ConnectorError):
            office.commands().do(name, **args)
    assert office.rows() == []


def test_the_worker_checks_itself_what_a_stage_may_use(office):
    office.ask()
    office.change(name="run_code", args={"code": "x"})
    office.runner.work(office.run_id)
    assert office.rows()[0].error == "'run_code' is not available in this stage." and office.started == 0


# Nothing is done twice, and not too much at once

def test_a_new_attempt_takes_over_work_that_is_under_way(office):
    go = threading.Event()
    office.report = lambda stopped: go.wait(20) and {"rows": 5}
    first = office.ask()
    worker = threading.Thread(target=office.runner.work, args=[office.run_id])
    worker.start()
    wait_until(lambda: office.started)
    office.replace_task()
    second = office.ask(attempt=2)
    go.set()
    worker.join(20)
    assert wait_until(lambda: second) == [{"report": {"rows": 5}}] and isinstance(wait_until(lambda: first)[0], Interrupted)
    assert office.started == 1 and len(office.rows()) == 1


def test_a_run_does_one_thing_at_a_time_also_with_two_workers(office):
    active, most, lock = [0], [0], threading.Lock()

    def watched(stopped):
        with lock:
            active[0] += 1
            most[0] = max(most[0], active[0])
        time.sleep(0.3)
        with lock:
            active[0] -= 1
        return {}
    office.report = watched
    with office.sessions.begin() as db:
        db.add_all([AgentCommand(run_id=office.run_id, task_id=office.task_id, task_attempt=1, name="validate", args={}, digest=str(i))
                    for i in range(3)])
    threads = [threading.Thread(target=office.new_runner().work, args=[office.run_id]) for _ in range(3)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert most[0] == 1 and office.started == 3 and {r.status for r in office.rows()} == {"succeeded"}


# Lost work

def test_a_lost_message_is_sent_again(office):
    outcome = office.ask()
    sqs = platform_client("sqs", office.env)
    url = sqs.get_queue_url(QueueName=office.env.name("sandbox-commands"))["QueueUrl"]
    wait_until(lambda: [sqs.delete_message(QueueUrl=url, ReceiptHandle=m["ReceiptHandle"])
                        for m in sqs.receive_message(QueueUrl=url).get("Messages", [])])
    office.worker.reconcile()
    assert not office.worker.poll_commands()  # it could still be on its way
    office.change(created_at=LONG_AGO)
    office.worker.reconcile()
    assert office.worker.poll_commands() and wait_until(lambda: outcome) == [{"report": {"rows": 5}}]


def test_another_worker_takes_over_and_the_old_one_cannot_overwrite(office):
    outcome = office.ask()
    taken = office.runner._take(office.run_id)  # and then this worker freezes
    other = office.new_runner()
    other.work(office.run_id)
    assert office.started == 0  # it could still be alive
    office.change(heartbeat_at=LONG_AGO)
    second = other._take(office.run_id)
    assert second.attempt == 2
    office.report = lambda stopped: {"rows": "stolen"}
    office.runner._carry_out(taken)  # wakes up
    assert office.rows()[0].status == "running"
    office.report = lambda stopped: {"rows": 5}
    other._carry_out(second)
    assert wait_until(lambda: outcome) == [{"report": {"rows": 5}}]


def test_a_command_that_keeps_killing_the_worker_is_given_up(office):
    outcome = office.ask()
    for _ in range(MAX_ATTEMPTS):
        assert office.runner._take(office.run_id)
        office.change(heartbeat_at=LONG_AGO)
    office.runner.work(office.run_id)
    assert "stopped the platform's worker 3 times" in str(wait_until(lambda: outcome)[0]) and office.started == 0


# Work that nobody needs any more

def test_cancelling_a_run_stops_the_work(office):
    office.env.heartbeat_seconds = 0.2
    office.report = lambda stopped: {"stopped": stopped.wait(20)}
    outcome = office.ask()
    worker = threading.Thread(target=office.runner.work, args=[office.run_id])
    worker.start()
    wait_until(lambda: office.started)
    runs.cancel(office.sessions, office.run_id, "amy")
    worker.join(10)
    assert not worker.is_alive() and isinstance(wait_until(lambda: outcome)[0], Interrupted)
    assert (office.rows()[0].status, office.rows()[0].result) == ("cancelled", None)


def test_what_a_replaced_agent_asked_for_is_not_started(office):
    office.ask()
    office.replace_task()
    office.runner.work(office.run_id)
    assert office.rows()[0].status == "cancelled" and office.started == 0


def test_a_result_that_nobody_came_for_is_erased(office):
    office.ask()
    office.change(status="succeeded", result={"rows": "real"}, ended_at=LONG_AGO, task_attempt=9)
    office.worker.reconcile()
    assert office.rows()[0].result is None


# For real

def test_a_killed_worker_does_not_lose_the_work(factory, tmp_path):
    """Real processes and containers. The agent service has no container tool at all."""
    blocked = {**OK, "status": "blocked", "excluded_columns": [], "findings": [{"kind": "other", "column": None, "detail": "Enough."}]}
    world, log = factory, tmp_path / "log.txt"
    world.env.agent_service_url = f"http://127.0.0.1:{free_port()}"
    world.env.stale_seconds, world.env.heartbeat_seconds, world.env.llm_config = 6, 1, tmp_path / "llm.yaml"
    script = {**SCRIPT, "supervisor.plan.result": [{"data": plan_draft()}], "discovery.validate": [tool("validate"), {"text": "x"}],
              "discovery.validate.result": [{"data": blocked}]}
    write_script(world.env.llm_config, script)
    run_id = world.start(script, goal=GOAL, plan=False)
    approve(world, run_id, "plan")

    def command():
        with world.sessions() as db:
            return db.scalar(select(AgentCommand).where(AgentCommand.run_id == run_id))
    with process("backend.agent_service", world.env, log, CONTAINER_COMMAND="there-is-no-container-tool"):
        with process("backend.worker", world.env, log):
            wait_until(lambda: (c := command()) and c.status == "running", 90)
        assert command().status == "running"  # the worker is dead, the agent still waits
        with process("backend.worker", world.env, log):
            try:
                wait_until(lambda: get_run(world.sessions, run_id).status == "completed", 120)
            except AssertionError:
                pytest.fail(log.read_text(errors="replace")[-3000:])
    done = command()
    assert (done.status, done.attempt, done.result) == ("succeeded", 2, None)
    assert get_task(world.sessions, run_id, "validate").attempt == 1  # the agent did not have to start again
    assert get_run(world.sessions, run_id).message == "Stopped at 'validate': Enough."
    with world.sessions() as db:
        assert db.scalar(select(func.count()).select_from(StageExecution).where(StageExecution.run_id == run_id, StageExecution.stage_key == "split")) == 0
