"""The agent service as a container: the contract of AgentCore Runtime, what it cannot do, and what happens when it is killed."""
import json
import time
from uuid import uuid4

import httpx
import pytest
from agent_container import IMAGE, agent_container, build
from running import GOAL, get_run, get_task, plan_draft, ping, process, slow, tool, wait_until
from sqlalchemy import select
from test_build import approve
from test_stages import OK, SCRIPT

from backend.db.models import AgentCommand
from backend.sandbox.local_container import container


@pytest.fixture(scope="module", autouse=True)
def image():
    build()


@pytest.fixture
def live(factory):
    factory.env.stale_seconds, factory.env.heartbeat_seconds = 6, 1
    return factory


def inside(settings, name, code):
    return json.loads(container(settings, "exec", name, "python", "-c", f"import json, os, glob, shutil, socket\nprint(json.dumps({code}))"))


def test_the_contract(live, tmp_path):
    with agent_container(live.env, tmp_path, slow(5)):
        run_id = live.start(goal=GOAL)
        live.worker.poll()
        task_id = get_task(live.sessions, run_id).id
        assert ping(live.env) == "Healthy"

        def invoke(task):
            return httpx.post(f"{live.env.agent_service_url}/invocations", json={"task_id": str(task)}, trust_env=False, timeout=30).json()["status"]
        start = time.monotonic()
        assert invoke(task_id) == "accepted" and time.monotonic() - start < 4  # the task itself takes 5 seconds
        assert ping(live.env) == "HealthyBusy"
        assert invoke(task_id) == invoke(uuid4()) == "ignored"
        wait_until(lambda: ping(live.env) == "Healthy")
        assert get_task(live.sessions, run_id).status == "succeeded"


def test_what_the_container_does_not_have(live, tmp_path):
    with agent_container(live.env, tmp_path, {}) as name:
        look = lambda code: inside(live.env, name, code)  # noqa: E731
        assert look("[shutil.which(x) for x in ('podman', 'docker', 'aws')]") == [None] * 3
        assert look("glob.glob('/var/run/*.sock') + glob.glob('/run/**/*.sock', recursive=True)") == []
        assert look("os.getuid()") == 1000
        assert look("[p for p in ('.env', '.local-state', 'tests', 'backend/worker', 'backend/api', 'backend/runtime/lab.py', "
                    "'backend/sandbox/local_container.py', 'backend/integrations/serving') if os.path.exists('/app/' + p)]") == []
        assert look("[os.access(p, os.W_OK) for p in ('/app', '/emulator', '/llm', '/home/app')]") == [False] * 4
    history = container(live.env, "history", "--no-trunc", "--format", "{{.CreatedBy}}", IMAGE) + container(live.env, "inspect", IMAGE)
    assert live.env.postgres_password.get_secret_value() not in history


BLOCKED = {**OK, "status": "blocked", "excluded_columns": [], "findings": [{"kind": "other", "column": None, "detail": "Enough."}]}


def test_a_killed_container_is_replaced_and_the_run_goes_on(live, tmp_path):
    """The agent is killed while the worker does what it asked for. A new container takes over."""
    script = {**SCRIPT, "supervisor.plan.result": [{"data": plan_draft()}], "discovery.validate": [tool("validate"), {"text": "x"}],
              "discovery.validate.result": [{"data": BLOCKED}]}
    run_id, log = live.start(script, goal=GOAL, plan=False), tmp_path / "log.txt"
    approve(live, run_id, "plan")

    def commands():
        with live.sessions() as db:
            return db.scalars(select(AgentCommand).where(AgentCommand.run_id == run_id).order_by(AgentCommand.created_at)).all()
    with agent_container(live.env, tmp_path, script) as name, process("backend.worker", live.env, log):
        wait_until(lambda: commands(), 90)
        container(live.env, "kill", name)
    assert get_task(live.sessions, run_id, "validate").status == "running"
    with agent_container(live.env, tmp_path, script), process("backend.worker", live.env, log):
        try:
            wait_until(lambda: get_run(live.sessions, run_id).status == "completed", 120)
        except AssertionError:
            pytest.fail(log.read_text(errors="replace")[-3000:])
    task = get_task(live.sessions, run_id, "validate")
    assert (task.attempt, task.failures) == (2, 1) and get_run(live.sessions, run_id).message == "Stopped at 'validate': Enough."
    assert commands()[-1].status == "succeeded" and all(c.result is None for c in commands())
