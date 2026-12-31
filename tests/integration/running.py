"""Helpers for tests that need a worker and an agent service."""
import os
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from uuid import uuid4

import httpx
import yaml
from langgraph.types import Command
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from backend.aws.bootstrap import DEMO_SECRET
from backend.db.engine import platform_engine
from backend.db.models import AgentTask, Plan, Project, Run, StageExecution
from backend.agent_service.executor import TaskExecutor
from backend.guardrails.approvals import questions
from backend.guardrails.budgets import Budget
from backend.integrations import service
from backend.llm.fake import FakeProvider
from backend.runtime import runs
from backend.settings import ROOT
from backend.worker.worker import Worker

GOAL = {"objective": "Call customers in time", "table": "customers", "target_column": "churned", "entity_column": "customer_id",
        "time_column": None, "problem_type": "binary_classification", "metric": "average_precision",
        "minimum_quality": None, "error_costs": "Missing one is worse", "assumptions": []}
RESULT = {"status": "ok", "findings": [], "recommendations": [], "open_questions": [], "excluded_columns": ["cancel_date"]}


def tool(name, **args):
    return {"tool_calls": [{"name": name, "args": args}]}


GOOD = {"supervisor.clarify": [{"text": "clear"}], "supervisor.clarify.result": [{"data": {"goal": GOAL}}],
        "discovery": [tool("list_tables"), tool("profile", table="customers"), {"text": "done"}],
        "discovery.result": [{"data": RESULT}],
        "supervisor.plan": [{"text": "ready"}]}


def plan_draft(change=None, rationale="Because."):
    """A valid plan. `change` maps a stage to new values, or to None to leave it out."""
    order = ["snapshot", "validate", "split", "features", "train", "evaluate", "register", "deploy", "monitor_setup"]
    stages = {key: {"key": key, "depends_on": order[max(i - 1, 0):i], "settings": [], "description": f"Do {key}"}
              for i, key in enumerate(order)}
    for key, values in (change or {}).items():
        stages[key] = None if values is None else {**stages.get(key, {"key": key, "depends_on": [], "settings": [], "description": ""}), **values}
    return {"stages": [s for s in stages.values() if s], "rationale": rationale}


GOOD["supervisor.plan.result"] = [{"data": plan_draft()}]


def slow(seconds):
    return {**GOOD, "discovery": [{**tool("list_tables"), "delay": seconds}, {"text": "done"}]}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_project(settings, sessions, name):
    with sessions.begin() as db:
        project = Project(name=f"{settings.resource_prefix}{name}")
        db.add(project)
        db.flush()
        row = service.connect_with_secret(settings, db, project.id, "postgres", settings.name(DEMO_SECRET))
        assert row.status == "connected", row.probe_result
        return project.id


def write_script(path, script):
    path.with_suffix(".script.yaml").write_text(yaml.safe_dump(script), encoding="utf-8")
    path.write_text(yaml.safe_dump({"provider": "fake", "fake": {"script": str(path.with_suffix(".script.yaml"))}}), encoding="utf-8")


def skip_plan(sessions, run_id):
    """As if a plan had already been written and approved. test_plan.py covers planning itself."""
    with sessions.begin() as db:
        db.add_all([
            AgentTask(run_id=run_id, stage_key="plan", agent="supervisor", status="succeeded", input={"version": 1}, result={}),
            StageExecution(run_id=run_id, stage_key="plan", owner="supervisor", status="succeeded"),
            Plan(run_id=run_id, version=1, graph={"stages": []}, approved_by="user:amy", approved_at=func.now())])


def wait_until(check, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if value := check():
            return value
        time.sleep(0.1)
    raise AssertionError(f"nothing happened within {seconds}s")


def get_run(sessions, run_id):
    with sessions() as db:
        return db.get_one(Run, run_id)


def get_task(sessions, run_id, stage="discover"):
    with sessions() as db:
        return db.scalar(select(AgentTask).where(AgentTask.run_id == run_id, AgentTask.stage_key == stage))


def skip_clarify(sessions, run_id, goal=GOAL):
    """As if the supervisor had already agreed the goal."""
    with sessions.begin() as db:
        db.add_all([
            AgentTask(run_id=run_id, stage_key="clarify", agent="supervisor", status="succeeded", input={}, result=goal),
            StageExecution(run_id=run_id, stage_key="clarify", owner="supervisor", status="succeeded")])


def make_sessions(settings):
    engine = platform_engine(settings)
    return engine, sessionmaker(engine, expire_on_commit=False)


@contextmanager
def process(module, settings, log, **more):
    """A real operating system process, so that it can be killed."""
    env = {**os.environ, "PLATFORM_DB": settings.platform_db, "SOURCE_DB": settings.source_db,
           "RESOURCE_PREFIX": settings.resource_prefix, "MIRROR_DIR": str(settings.mirror_dir),
           "MODELS_DIR": str(settings.models_dir), "LLM_CONFIG": str(settings.llm_config), "AGENT_SERVICE_URL": settings.agent_service_url,
           "API_URL": settings.api_url, "PREDICTION_API_URL": settings.prediction_api_url,
           "STALE_SECONDS": str(settings.stale_seconds), "HEARTBEAT_SECONDS": str(settings.heartbeat_seconds), **more}
    with open(log, "ab") as out:
        child = subprocess.Popen([sys.executable, "-m", module], cwd=ROOT, env=env, stdout=out, stderr=out)
    try:
        yield child
    finally:
        child.kill()
        child.wait()


def ping(settings):
    try:
        return httpx.get(f"{settings.agent_service_url}/ping", trust_env=False, timeout=5).json()["status"]
    except httpx.HTTPError:
        return None


class World:
    """`execute` also runs the approved plan, in real containers. Without it a run ends when the plan is approved."""
    def __init__(self, env, engine, sessions, execute=False):
        self.env, self.sessions, self.seen, self.script = env, sessions, [], GOOD
        world = self

        class Runner:
            def start(self, task_id):
                world.waiting.append(task_id)
        self.waiting = []
        self.worker = Worker(env, engine, Runner())
        if not execute:
            self.worker._graph._execute = lambda state: Command(goto="finish")

    def provider(self):
        world = self

        class Watched(FakeProvider):
            def reply(self, task, messages):
                world.seen.append((task, [str(m.content) for m in messages]))
                return super().reply(task, messages)
        return Watched(self.script)

    def start(self, script=GOOD, goal=None, plan=True, request="predict churn", steps=50):
        """`goal` skips the supervisor's questions. `plan` skips planning, with an approved plan."""
        self.script = script
        self.project = make_project(self.env, self.sessions, f"p-{uuid4()}")
        run_id = runs.start(self.env, self.sessions, self.project, request, "amy", Budget(cost_limit=5, step_limit=steps))
        if goal:
            skip_clarify(self.sessions, run_id, goal)
        if plan:
            skip_plan(self.sessions, run_id)
        return run_id

    def go(self, run_id):
        """Until nothing more happens by itself."""
        with self.commands_done(run_id):
            return self._go(run_id)

    @contextmanager
    def commands_done(self, run_id):
        """Does what agents ask the worker for, at the same time, as they wait for it."""
        stop, problems = threading.Event(), []

        def work():
            while not stop.wait(0.05):
                try:
                    self.worker.commands.work(run_id)
                except Exception as error:
                    problems.append(error)
                    return
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()
        assert not problems, problems

    def _go(self, run_id):
        for _ in range(80):
            busy = self.worker.poll()
            while self.waiting:
                executor, task_id = TaskExecutor(self.env, self.sessions, self.provider), self.waiting.pop()
                if attempt := executor.claim(task_id):
                    executor.run(task_id, attempt)
                    busy = True
            if not busy:
                return get_run(self.sessions, run_id)
        raise AssertionError("the run does not settle")

    def questions(self, run_id):
        with self.sessions() as db:
            return questions(db, run_id)

    def reply(self, question, text):
        return runs.reply(self.env, self.sessions, question.id, text, "amy")
