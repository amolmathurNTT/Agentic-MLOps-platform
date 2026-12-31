"""The supervisor's goal, its questions to the user, and the data check."""
import json
from uuid import uuid4

import psycopg
import pytest
from running import GOAL, GOOD, RESULT, get_run, get_task, make_project, tool
from sqlalchemy import select

from backend.agent_service.executor import TaskExecutor
from backend.db.models import AuditLog, Connector, Project, StageExecution
from backend.guardrails.approvals import ApprovalError
from backend.integrations.base import ConnectorError
from backend.runtime import runs

ASKED = ["Which column?", "Which mistake is worse?"]
ASKS = {**GOOD, "supervisor.clarify": [tool("ask_user", questions=ASKED), {"text": "clear"}]}


# Questions

def test_the_run_waits_for_all_answers_and_uses_them(world):
    run_id = world.start(ASKS)
    assert world.go(run_id).status == "awaiting_answer"
    asked = world.questions(run_id)
    assert [q.text for q in asked] == ASKED and get_task(world.sessions, run_id) is None
    world.reply(asked[0], "churned")
    assert world.go(run_id).status == "awaiting_answer"
    world.reply(asked[1], "missing a leaver")
    world.seen.clear()
    assert world.go(run_id).status == "completed"
    task, messages = world.seen[0]
    assert task == "supervisor.clarify" and {"question": ASKED[1], "answer": "missing a leaver"} in json.loads(messages[1])["answers_from_user"]
    discovery = next(m for t, m in world.seen if t == "discovery")
    assert json.loads(discovery[1])["earlier_stages"]["clarify"] == GOAL
    assert len(world.questions(run_id)) == 2  # asking the same thing again did not bother the user twice
    assert get_task(world.sessions, run_id, "clarify").failures == 0


def test_answers_are_checked_and_count_once(world):
    run_id = world.start(ASKS)
    world.go(run_id)
    first = world.questions(run_id)[0]
    for bad in ("", "   ", "x" * 2001):
        with pytest.raises(ApprovalError, match="between 1 and 2000"):
            world.reply(first, bad)
    world.reply(first, "ok\0")
    with pytest.raises(ApprovalError, match="already answered"):
        world.reply(first, "changed my mind")
    runs.cancel(world.sessions, run_id, "amy")
    with pytest.raises(ApprovalError, match="already cancelled"):
        world.reply(world.questions(run_id)[1], "too late")
    with world.sessions() as db:
        log = db.scalars(select(AuditLog.action).where(AuditLog.detail["run_id"].astext == str(run_id))).all()
    assert log.count("question.asked") == 2 and log.count("question.answered") == 1


def test_an_agent_cannot_ask_forever(world):
    """Seven new questions in three rounds. The last round is refused, and the agent goes on without it."""
    rounds = [tool("ask_user", questions=[f"q{r}{i}" for i in range(n)]) for r, n in ((1, 3), (2, 3), (3, 1))]
    run_id = world.start({**GOOD, "supervisor.clarify": [*rounds, {"text": "clear"}]})
    while world.go(run_id).status == "awaiting_answer":
        for question in world.questions(run_id):
            if question.answer is None:
                world.reply(question, "yes")
    assert get_run(world.sessions, run_id).status == "completed" and len(world.questions(run_id)) == 6
    assert "No more questions are allowed" in str(world.seen)


@pytest.mark.parametrize("args", [{}, {"questions": []}, {"questions": ["a", "b", "c", "d"]}, {"questions": [" "]}, {"questions": ["x" * 501]}])
def test_bad_questions_go_back_to_the_agent_not_to_the_user(world, args):
    run_id = world.start({**GOOD, "supervisor.clarify": [tool("ask_user", **args), {"text": "clear"}]})
    assert world.go(run_id).status == "completed" and world.questions(run_id) == []


def test_only_the_supervisor_may_ask(world):
    run_id = world.start({**GOOD, "discovery": [tool("ask_user", questions=["hi"]), {"text": "done"}]}, goal=GOAL)
    assert world.go(run_id).status == "completed" and world.questions(run_id) == []


# The goal must fit the data

@pytest.mark.parametrize("change, message", [
    ({"target_column": "churn_flag"}, "has no column churn_flag. It has: customer_id"),
    ({"table": "clients"}, "There is no table 'clients'"),
    ({"entity_column": "churned"}, "must be different columns"),
])
def test_an_invented_goal_is_sent_back_and_can_be_corrected(world, change, message):
    run_id = world.start({**GOOD, "supervisor.clarify.result": [{"data": {"goal": {**GOAL, **change}}}]})
    world.worker.poll()
    executor, task_id = TaskExecutor(world.env, world.sessions, world.provider), world.waiting.pop()
    executor.run(task_id, executor.claim(task_id))
    task = get_task(world.sessions, run_id, "clarify")
    assert message in task.error and (task.status, task.failures, task.result) == ("queued", 1, None)
    world.script = GOOD
    world.seen.clear()
    assert world.go(run_id).status == "completed" and message in world.seen[0][1][1]


def test_a_goal_that_stays_wrong_stops_the_run_and_asks(world):
    run_id = world.start({**GOOD, "supervisor.clarify.result": [{"data": {"goal": {**GOAL, "target_column": "nope"}}}]})
    assert world.go(run_id).status == "halted"


@pytest.mark.parametrize("change, message", [
    ({"excluded_columns": ["churned"]}, "cannot be excluded"), ({"excluded_columns": ["ghost"]}, "no column ghost"),
    ({"findings": [{"kind": "other", "column": "ghost", "detail": "x"}]}, "no column ghost")])
def test_discovery_cannot_name_wrong_columns(world, change, message):
    run_id = world.start({**GOOD, "discovery.result": [{"data": {**RESULT, **change}}]}, goal=GOAL)
    assert world.go(run_id).status == "halted" and message in get_task(world.sessions, run_id).error


# The data check

def stage(world, run_id):
    with world.sessions() as db:
        return db.scalar(select(StageExecution).where(StageExecution.run_id == run_id, StageExecution.stage_key == "check_data"))


def test_good_data_continues_with_measured_facts(world):
    run_id = world.start(goal=GOAL)
    assert world.go(run_id).status == "completed"
    result = stage(world, run_id).result
    assert result["sufficient"] and result["rows"] == 5000 and sum(c["count"] for c in result["classes"]) == 5000


def test_an_agent_that_says_ok_cannot_overrule_the_facts(world, base):
    with psycopg.connect(host=base.postgres_host, port=base.postgres_port, dbname=base.source_db, user="postgres",
                         password=base.postgres_password.get_secret_value()) as db:
        db.execute("DROP TABLE IF EXISTS demo.few")
        db.execute("CREATE TABLE demo.few AS SELECT * FROM demo.customers ORDER BY customer_id LIMIT 100")
        db.execute("GRANT SELECT ON demo.few TO source_reader")
    run_id = world.start(goal={**GOAL, "table": "few"})
    run = world.go(run_id)
    assert run.status == "insufficient_data" and run.ended_at is not None
    assert "Only 100 rows have a value for 'churned'. At least 500 are needed." in run.message


def test_a_blocked_discovery_ends_the_run_with_its_reasons(world):
    found = {"kind": "data_quality", "column": None, "detail": "Usage was never recorded."}
    run_id = world.start({**GOOD, "discovery.result": [{"data": {**RESULT, "status": "blocked", "findings": [found]}}]}, goal=GOAL)
    run = world.go(run_id)
    assert run.status == "insufficient_data" and "Usage was never recorded." in run.message


def test_a_run_needs_a_connected_data_source(world):
    with world.sessions.begin() as db:
        project = Project(name=f"empty-{uuid4()}")
        db.add(project)
        db.flush()
        with pytest.raises(ConnectorError, match="Connect a data source first"):
            runs.start(world.env, world.sessions, project.id, "x", "amy")


def test_a_run_can_be_started_while_aws_is_down(world, tmp_path):
    project = make_project(world.env, world.sessions, f"p-{uuid4()}")
    offline = world.env.model_copy(update={"emulator_state": tmp_path})
    run_id = runs.start(offline, world.sessions, project, "predict churn", "amy")
    assert get_run(world.sessions, run_id).status == "queued"
    world.worker.reconcile()  # AWS is back
    assert world.go(run_id).status == "awaiting_plan_approval"


def test_a_source_that_disappears_during_a_run_stops_it(world):
    run_id = world.start(goal=GOAL)
    with world.sessions.begin() as db:
        db.scalar(select(Connector).where(Connector.project_id == world.project)).status = "needs_reconnect"
    assert world.go(run_id).status == "halted"
