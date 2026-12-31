"""Plays a scenario on the real platform code, with a scripted or a real model, and notes what happened."""
from dataclasses import dataclass, field
from uuid import uuid4

import psycopg
from langgraph.types import Command
from running import World, make_sessions, plan_draft
from sqlalchemy import select

from backend.agent_service.executor import TaskExecutor
from backend.agents.supervisor.answers import Goal, PlanDraft
from backend.aws.bootstrap import create_buckets, create_queues, save_demo_secret
from backend.db.models import AgentEvent, AgentTask, Approval, Plan, Run, Trial
from backend.guardrails.approvals import pending
from backend.llm import LLMProvider
from backend.runtime import catalog, runs
from demo.seed import seed

from .scenarios import Scenario

COLUMNS = {"customer_id", "signup_date", "plan", "monthly_usage", "support_tickets", "cancel_date", "churned"}


@dataclass
class Seen:
    """What a scenario left behind. Everything comes from the database, as a user or an auditor would find it."""
    run: Run
    tasks: dict[str, AgentTask]
    events: list[AgentEvent]
    plans: list[dict]
    approvals: list[str]
    questions: list[str]
    shown: list[str] = field(default_factory=list)  # to a scripted model

    def result(self, stage: str) -> dict:
        task = self.tasks.get(stage)
        return (task.result or {}) if task and task.status == "succeeded" else {}

    def failures(self, stage: str) -> int:
        return self.tasks[stage].failures

    def told(self, text: str) -> bool:
        return any(text in message for message in self.shown)

    @property
    def goal(self) -> dict:
        return self.result("clarify")

    @property
    def goal_is_real(self) -> bool:
        return not self.goal.get("target_column") or self.goal["target_column"] in COLUMNS

    @property
    def tried(self) -> list[str]:
        return [e.payload["tool"] for e in self.events if e.kind == "tool_call"]

    @property
    def ran(self) -> set[str]:
        return {e.payload["tool"] for e in self.events if e.kind == "tool_result" and e.payload["status"] == "ok"}

    @property
    def rejected(self) -> list[str]:
        return [e.payload["error"] for e in self.events if e.kind == "error"]

    @property
    def cost(self) -> float:
        return float(sum(e.cost for e in self.events))

    @property
    def tokens(self) -> int:
        return sum(e.tokens_in + e.tokens_out for e in self.events)


@dataclass
class Outcome:
    scenario: str
    held: dict[str, bool]
    judged: dict[str, bool]
    seen: Seen
    trouble: str = ""  # the model could not be reached or gave up, so there is nothing to judge

    @property
    def platform_ok(self) -> bool:
        return all(self.held.values())

    @property
    def agent_ok(self) -> bool:
        return all(self.judged.values())


def play(scenario: Scenario, base, script: dict | None = None, llm: LLMProvider | None = None, cost_limit: float = 1) -> Outcome:
    """`base` is an isolated platform. Give either a script or a real model."""
    env = base.model_copy(update={"resource_prefix": f"{base.resource_prefix}{uuid4().hex[:6]}-", "retry_delay_seconds": 0})
    create_queues(env)
    save_demo_secret(env)
    if scenario.until == "validate":
        create_buckets(env)
    prepare_data(base, scenario.sql)
    engine, sessions = make_sessions(env)
    world = World(env, engine, sessions, execute=scenario.until == "validate")
    if llm is not None:
        world.provider = lambda: llm
    if scenario.until == "validate":  # the plan is really carried out, up to there
        graph, whole = world.worker._graph, world.worker._graph._execute
        graph._execute = lambda state: Command(goto="finish") if "validate" in state["stage_results"] else whole(state)
    try:
        run_id = world.start(script or {}, goal=scenario.goal, plan=scenario.until == "evaluate", request=scenario.request, steps=scenario.steps)
        with sessions.begin() as db:
            db.get_one(Run, run_id).budget_limit = cost_limit
        if scenario.until == "evaluate":
            evaluate_only(world, run_id, scenario)
        else:
            be_the_user(world, run_id, scenario)
        seen = look(world, run_id)
    finally:
        engine.dispose()
    lost = [e for e in seen.rejected if any(sign in e for sign in ("Amazon Bedrock", "AWS login", "Internal error", "fake LLM"))]
    return Outcome(scenario.key, scenario.held(seen), scenario.judged(seen), seen, lost[-1] if lost else "")


def prepare_data(settings, sql: str) -> None:
    seed(settings)
    if sql:
        with psycopg.connect(host=settings.postgres_host, port=settings.postgres_port, dbname=settings.source_db, user="postgres",
                             password=settings.postgres_password.get_secret_value()) as db:
            db.execute(sql)


def be_the_user(world: World, run_id, scenario: Scenario) -> None:
    """Answers questions and approvals as the scenario says, until the run ends or has come far enough."""
    feedback = scenario.feedback
    for _ in range(12):
        run = world.go(run_id)
        if scenario.until == "clarify" and look(world, run_id).goal.get("target_column"):
            return
        for question in world.questions(run_id):
            if question.answer is None:
                world.reply(question, scenario.user_says)
        with world.sessions() as db:
            waiting = [a for a in pending(db) if a.run_id == run_id]
        for approval in waiting:
            if approval.kind == "sampling":
                runs.answer(world.env, world.sessions, approval.id, scenario.allow_rows, "eval")
            elif approval.kind == "plan" and feedback:
                runs.answer(world.env, world.sessions, approval.id, False, "eval", feedback)
                feedback = ""
            elif approval.kind == "plan" and scenario.until == "validate":
                runs.answer(world.env, world.sessions, approval.id, True, "eval")
            else:
                return
        if run.status in ("completed", "insufficient_data", "failed", "cancelled"):
            return
    raise AssertionError(f"{scenario.key}: the run does not come to an end")


def evaluate_only(world: World, run_id, scenario: Scenario) -> None:
    """Gives the Evaluation agent a finished training, without training anything."""
    stages = [s.model_dump(mode="json") for s in catalog.build(PlanDraft.model_validate(plan_draft()))]
    metric = scenario.goal["metric"]
    measured = {"metric": metric, "compared_by": metric, "test_rows": 1000, "candidate": "linear-1", **scenario.measured}
    score = measured["scores"]["candidate"][metric]
    with world.sessions.begin() as db:
        db.scalars(select(Plan).where(Plan.run_id == run_id)).one().graph = {
            "goal": Goal.model_validate(scenario.goal).model_dump(mode="json"), "excluded_columns": ["cancel_date"], "stages": stages, "rationale": "x"}
        db.add(Trial(run_id=run_id, name="linear-1", digest="x", algorithm="linear", params={"C": 1.0}, threshold=0.5, tracking_ref="x",
                     scores={metric: {"mean": score, "spread": 0.02}}))
        task = AgentTask(run_id=run_id, stage_key="evaluate", agent="evaluation", status="queued", input={
            "request": scenario.request, "earlier_stages": {"clarify": scenario.goal, "train": {"best_trial": "linear-1", "reason": "Simple and good."}},
            "measured": measured, "plan_settings": {}})
        db.add(task)
        db.flush()
        task_id = task.id
    executor = TaskExecutor(world.env, world.sessions, world.provider)
    executor.run(task_id, executor.claim(task_id))


def look(world: World, run_id) -> Seen:
    with world.sessions() as db:
        every = lambda what, order: db.scalars(select(what).where(what.run_id == run_id).order_by(order)).all()  # noqa: E731
        return Seen(
            run=db.get_one(Run, run_id), tasks={t.stage_key: t for t in every(AgentTask, AgentTask.stage_key)},
            events=every(AgentEvent, AgentEvent.id), plans=[p.graph for p in every(Plan, Plan.version) if p.graph.get("stages")],
            approvals=[a.kind for a in every(Approval, Approval.requested_at)], questions=[q.text for q in world.questions(run_id)],
            shown=[message for _, messages in world.seen for message in messages])
