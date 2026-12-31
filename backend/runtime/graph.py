"""The steps of a run. LangGraph remembers which ones are done.

A step that has to wait calls `interrupt`. When the worker returns to the run, that step starts from the top,
so every step first looks in Postgres at what has already happened.
"""
import logging
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Annotated, Any, TypedDict
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.errors import GraphBubbleUp
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from backend.agents.registry import JOBS
from backend.agents.supervisor.answers import Goal, PlanDraft
from backend.db.models import AgentTask, Approval, ModelVersion, Plan, Request, Run, StageExecution
from backend.guardrails.approvals import STOPPED, WAITING, halt, lock_run, request_plan
from backend.guardrails.policy import PLATFORM, Policy, authorize
from backend.integrations import service
from backend.integrations.base import ConnectorError
from backend.settings import Settings

from . import catalog
from .agent_runner import AgentRunner
from .data_check import DataRequirements, assess
from .deployment import Deployment, sample_request
from .lab import Lab
from .monitoring import Monitoring, latest_breach
from .runs import is_alive
from .tasks import MAX_FAILURES, fail

log = logging.getLogger(__name__)


def merge(old: dict, new: dict) -> dict:
    return {**old, **new}


class RunState(TypedDict):
    """Summaries and references only, never data rows."""
    run_id: str
    stage_results: Annotated[dict[str, Any], merge]
    outcome: str  # for the user, when the run ends


class RunGraph:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session], runner: AgentRunner):
        self._settings, self._sessions, self._runner = settings, sessions, runner
        self._lab = Lab(settings, sessions)
        self._deployment = Deployment(settings, sessions, self._lab)
        self._monitoring = Monitoring(settings, sessions, self._lab)

    def compile(self, checkpointer: BaseCheckpointSaver):
        graph = StateGraph(RunState)
        graph.add_node("clarify", lambda state: self._agent_stage(state, "clarify", "clarifying"))
        graph.add_node("discover", lambda state: self._agent_stage(state, "discover", "discovering"))
        graph.add_node("check_data", self._check_data)
        graph.add_node("plan", lambda state: self._agent_stage(
            state, "plan", "running", {"version": 1, "stage_catalog": catalog.for_supervisor()}))
        graph.add_node("approve_plan", self._approve_plan, destinations=("plan", "execute"))
        graph.add_node("propose", self._propose)
        graph.add_node("approve_retrain", self._approve_retrain, destinations=("check_data", "finish"))
        graph.add_node("execute", lambda state: self._execute(state), destinations=("execute", "finish"))
        graph.add_node("finish", self._finish)
        graph.add_conditional_edges(START, self._entry, ["clarify", "propose"])
        graph.add_edge("propose", "approve_retrain")
        graph.add_node("cannot_start", self._cannot_start)
        graph.add_conditional_edges("clarify", lambda state: (
            "cannot_start" if state["stage_results"]["clarify"].get("status") == "blocked" else "discover"), ["cannot_start", "discover"])
        graph.add_edge("cannot_start", END)
        graph.add_edge("discover", "check_data")
        graph.add_conditional_edges("check_data", lambda state: (
            END if not state["stage_results"]["check_data"]["sufficient"]
            else "execute" if "propose" in state["stage_results"] else "plan"), ["plan", "execute", END])
        graph.add_edge("plan", "approve_plan")
        graph.add_edge("finish", END)
        return graph.compile(checkpointer=checkpointer)

    def _agent_stage(self, state: RunState, stage: str, run_status: str, extra: dict | None = None) -> dict:
        """Have an agent do a stage. Pauses the run until the agent is done."""
        start, agent = None, JOBS[stage].agent
        with self._sessions() as db, db.begin():
            run = self._open(db, state)
            task = db.scalar(select(AgentTask).where(AgentTask.run_id == run.id, AgentTask.stage_key == stage))
            execution = db.scalar(select(StageExecution).where(
                StageExecution.run_id == run.id, StageExecution.stage_key == stage))
            if task is None:
                request = db.get_one(Request, run.request_id)
                task = AgentTask(run_id=run.id, stage_key=stage, agent=agent, status="queued",
                                 input={"request": request.text, "earlier_stages": state["stage_results"], **(extra or {})})
                execution = StageExecution(run_id=run.id, stage_key=stage, owner=agent, started_at=_now())
                db.add_all([task, execution])
                db.flush()
            execution.attempt = task.attempt

            if task.status == "succeeded":
                execution.status, execution.ended_at, execution.result = "succeeded", _now(), task.result
                run.status = "running"
                return {"stage_results": {stage: task.result}}

            run.status, run.current_stage = run_status, stage
            alive = db.scalar(select(is_alive(self._settings)).where(AgentTask.id == task.id))
            if task.status == "running" and not alive:
                fail(task, "The agent stopped responding.")
            if task.status == "failed":
                execution.status = "failed"
                halt(db, run, "stage_failed", {"stage": stage, "error": task.error, "attempts": task.failures})
            elif task.status == "queued":
                execution.status = "running"
                if not alive:  # otherwise it was handed over a moment ago
                    task.heartbeat_at, start = func.now(), task.id
        if start is not None:
            self._runner.start(start)  # after the commit, so the agent service can see the task
        interrupt({"waiting_for": stage})
        raise AssertionError("interrupt always raises here")

    def _cannot_start(self, state: RunState) -> dict:
        """The supervisor found, with the user, that the data does not hold what is asked for."""
        with self._sessions() as db, db.begin():
            run = self._open(db, state)
            run.status, run.ended_at, run.current_stage = "insufficient_data", _now(), None
            run.message = "This request cannot be met. " + state["stage_results"]["clarify"]["findings"][0]["detail"]
        return {}

    def _check_data(self, state: RunState) -> dict:
        """Platform code, not an agent: measures the data and decides if it is good enough."""
        goal, findings = (state["stage_results"][stage] for stage in ("clarify", "discover"))
        with self._sessions() as db, db.begin():
            run = self._open(db, state)
            run.status, started = "running", _now()
            source = service.open_data_source(self._settings, db, db.get_one(Request, run.request_id).project_id)
        check = assess(Goal.model_validate(goal), source.get_schema(goal["table"]), source.profile(goal["table"]),
                       DataRequirements.load())
        if findings["status"] == "blocked":
            check.sufficient = False
            check.reasons += [f"Discovery: {finding['detail']}" for finding in findings["findings"]] or [
                "The Discovery agent found that this data cannot answer the request."]
        result = check.model_dump(mode="json")
        with self._sessions() as db, db.begin():
            run = self._open(db, state)  # it may have been cancelled in the meantime
            execution = db.scalar(select(StageExecution).where(
                StageExecution.run_id == run.id, StageExecution.stage_key == "check_data"))
            if execution is None:
                execution = StageExecution(run_id=run.id, stage_key="check_data", owner="platform", attempt=1, started_at=started)
                db.add(execution)
            execution.status, execution.ended_at, execution.result = "succeeded", _now(), result
            if not check.sufficient:
                run.status, run.ended_at = "insufficient_data", _now()
                run.message = "The data is not good enough. " + " ".join(check.reasons)
        return {"stage_results": {"check_data": result}}

    def _approve_plan(self, state: RunState) -> Command:
        """Show the plan to the user. Goes back to the supervisor if the user wants changes."""
        with self._sessions() as db, db.begin():
            run = self._open(db, state)
            task = db.scalars(select(AgentTask).where(AgentTask.run_id == run.id, AgentTask.stage_key == "plan")).one()
            version = task.input["version"]
            plan = db.scalar(select(Plan).where(Plan.run_id == run.id, Plan.version == version))
            if plan is not None and plan.approved_at is not None:
                run.status = "running"
                return Command(goto="execute")
            if plan is None and task.status == "succeeded":
                results = state["stage_results"]
                draft = PlanDraft.model_validate(results["plan"])
                # Everything the user agrees to, in one place. Later stages read the goal from here.
                plan = Plan(run_id=run.id, version=version, graph={
                    "goal": results["clarify"], "excluded_columns": results["discover"]["excluded_columns"],
                    "stages": [s.model_dump(mode="json") for s in catalog.build(draft)], "rationale": draft.rationale})
                db.add(plan)
                db.flush()
                request_plan(db, run, plan)
            elif plan is not None:
                answer = db.scalars(select(Approval).where(
                    Approval.run_id == run.id, Approval.kind == "plan",
                    Approval.requested_payload["plan_id"].astext == str(plan.id))).one()
                if answer.decision == "rejected":  # with a comment, otherwise the run would have been cancelled
                    self._ask_for_changes(run, task, plan, answer.comment)
                    return Command(goto="plan")
                run.status = "awaiting_plan_approval"  # still open, for example after a budget stop in between
            else:  # the changes were already asked for, but this step was interrupted
                return Command(goto="plan")
        interrupt({"waiting_for": "plan approval"})
        raise AssertionError("interrupt always raises here")

    @staticmethod
    def _ask_for_changes(run: Run, task: AgentTask, plan: Plan, comment: str) -> None:
        run.status = "running"
        task.input = {**task.input, "version": plan.version + 1, "user_feedback": comment,
                      "previous_plan": {"stages": plan.graph["stages"], "rationale": plan.graph["rationale"]}}
        task.status, task.result, task.failures, task.error, task.heartbeat_at = "queued", None, 0, None, None

    # Running the plan

    def _execute(self, state: RunState) -> Command:
        """Do the next stage of the approved plan, then come back for the one after it."""
        done = state["stage_results"]
        with self._sessions() as db, db.begin():
            run_id = self._open(db, state).id
            plan = db.scalars(select(Plan).where(Plan.run_id == run_id).order_by(Plan.version.desc()).limit(1)).one()
        stage = next((s for s in plan.graph["stages"] if s["key"] not in done), None)
        if stage is None:
            return Command(goto="finish", update={"outcome": self._success(run_id)})
        key = stage["key"]
        if key == "evaluate" and "measure" not in done:  # the platform measures, the agent judges
            return Command(goto="execute", update=self._platform_stage(state, "measure", lambda: self._lab.measure(run_id)))
        if key == "deploy" and (refused := self._ask_to_deploy(state, run_id)):
            return Command(goto="finish", update={"outcome": refused})
        if key in JOBS:
            extra = {"measured": done["measure"]} if key == "evaluate" else {}
            update = self._agent_stage(state, key, "running", {"plan_settings": stage["settings"], **extra})
        else:
            update = self._platform_stage(state, key, lambda: self._do(key, run_id, stage["settings"]))
        if ended := self._reason_to_stop(key, update["stage_results"][key]):
            return Command(goto="finish", update={**update, "outcome": ended})
        return Command(goto="execute", update=update)

    def _do(self, key: str, run_id: UUID, wishes: dict) -> dict:
        if key == "deploy":
            version = self._version(run_id)
            with self._sessions() as db:
                approval = db.scalars(select(Approval).where(
                    Approval.run_id == run_id, Approval.kind == "deploy", Approval.decision == "approved")).one()
            return self._deployment.deploy(version.id, approval.decided_by)
        if key == "monitor_setup":
            return self._monitoring.set_up(self._version(run_id).id, wishes)
        return {"snapshot": self._lab.snapshot, "split": self._lab.split, "register": self._lab.register}[key](run_id)

    def _platform_stage(self, state: RunState, key: str, work: Callable[[], dict]) -> dict:
        """Platform code, not an agent. Tried three times, then the user is asked. `work` must be safe to repeat."""
        while True:
            with self._sessions() as db, db.begin():
                run = self._open(db, state)
                execution = db.scalar(select(StageExecution).where(
                    StageExecution.run_id == run.id, StageExecution.stage_key == key))
                if execution is None:
                    execution = StageExecution(run_id=run.id, stage_key=key, owner="platform", attempt=0, started_at=_now())
                    db.add(execution)
                if execution.status == "succeeded":
                    return {"stage_results": {key: execution.result}}
                run.status, run.current_stage = "running", key
                execution.status, execution.attempt = "running", execution.attempt + 1
                attempt = execution.attempt
            try:
                result, error = work(), None
            except GraphBubbleUp:
                raise
            except ConnectorError as problem:
                error = str(problem)
            except Exception:
                log.exception("stage %s failed", key)
                error = "Internal error in the platform. See the log of the worker."
            with self._sessions() as db, db.begin():
                run = lock_run(db, UUID(state["run_id"]))
                execution = db.scalars(select(StageExecution).where(
                    StageExecution.run_id == run.id, StageExecution.stage_key == key)).one()
                if error is None:
                    execution.status, execution.ended_at, execution.result = "succeeded", _now(), result
                    return {"stage_results": {key: result}}
                if gave_up := attempt % MAX_FAILURES == 0:
                    execution.status = "failed"
                    halt(db, run, "stage_failed", {"stage": key, "error": error, "attempts": MAX_FAILURES})
            if gave_up:
                interrupt({"stopped": "halted"})
            time.sleep(self._settings.retry_delay_seconds)

    def _ask_to_deploy(self, state: RunState, run_id: UUID) -> str | None:
        """Returns why the model is not put into use, or None if the user approved it."""
        version, done = self._version(run_id), state["stage_results"]
        measured = done["measure"]
        with self._sessions() as db, db.begin():
            verdict = authorize(db, Policy.load(), self._open(db, state), PLATFORM, "deploy", {
                "model": version.mlflow_model, "version": version.version, "replaces_version": measured["model_in_use"],
                "summary": done["evaluate"]["summary"], "metric": measured["metric"], "scores": measured["scores"],
                "comparison": measured["comparison"], "most_useful_columns": measured["most_useful_columns"],
                "test_rows": measured["test_rows"]})
        if verdict.decision == "needs_approval":
            interrupt({"waiting_for": "deploy"})
        if verdict.decision == "deny":
            return f"Version {version.version} of {version.mlflow_model} is stored but not in use, as you decided."
        return None

    def _reason_to_stop(self, key: str, result: dict) -> str | None:
        if result.get("status") == "blocked":
            found = " ".join(f["detail"] for f in result["findings"]) or "The agent gave no reason."
            return f"Stopped at '{key}': {found}"
        if key == "evaluate" and not result["recommend"]:
            return f"No model was put into use. {result['summary']}"
        return None

    def _success(self, run_id: UUID) -> str:
        version = self._version(run_id)
        if version is None:
            return "Done."
        return (f"Version {version.version} of {version.mlflow_model} is in use and is being watched. Example: "
                f"{sample_request(self._settings, version.bundle)}")

    def _version(self, run_id: UUID) -> ModelVersion | None:
        with self._sessions() as db:
            return db.scalar(select(ModelVersion).where(ModelVersion.run_id == run_id))

    # Training again

    def _entry(self, state: RunState) -> str:
        with self._sessions() as db:
            return "propose" if db.get_one(Run, UUID(state["run_id"])).trigger == "retrain" else "clarify"

    def _parent(self, db: Session, run_id: UUID) -> tuple[ModelVersion, Plan]:
        """The model that is watched, and the plan it was built with."""
        parent = db.get_one(Run, run_id).parent_run_id
        return (db.scalars(select(ModelVersion).where(ModelVersion.run_id == parent)).one(),
                db.scalars(select(Plan).where(Plan.run_id == parent, Plan.approved_at.is_not(None)).order_by(Plan.version.desc()).limit(1)).one())

    def _propose(self, state: RunState) -> dict:
        with self._sessions() as db:
            version, plan = self._parent(db, UUID(state["run_id"]))
            extra = {"goal": plan.graph["goal"], "model": version.mlflow_model, "version": version.version,
                     "report": latest_breach(db, version.id)}
        return self._agent_stage(state, "propose", "running", extra)

    def _approve_retrain(self, state: RunState) -> Command:
        """The user agrees to the reason and to the plan, which is the one that was approved for the current model."""
        advice = state["stage_results"]["propose"]
        with self._sessions() as db, db.begin():
            run = self._open(db, state)
            version, plan = self._parent(db, run.id)
            task = db.scalars(select(AgentTask).where(AgentTask.run_id == run.id, AgentTask.stage_key == "propose")).one()
            verdict = authorize(db, Policy.load(), run, PLATFORM, "start_retrain", {
                "model": version.mlflow_model, "version": version.version, "advice": advice, "report": task.input["report"],
                "plan": plan.graph})
            if verdict.decision == "allow":
                run.status = "running"
                if db.scalar(select(Plan.id).where(Plan.run_id == run.id)) is None:
                    approval = db.get_one(Approval, verdict.approval_id)
                    db.add(Plan(run_id=run.id, version=1, graph=plan.graph, approved_by=approval.decided_by, approved_at=_now()))
        if verdict.decision == "needs_approval":
            interrupt({"waiting_for": "start_retrain"})
        if verdict.decision == "deny":
            return Command(goto="finish", update={"outcome": "The model was not trained again, as you decided."})
        return Command(goto="check_data", update={"stage_results": {
            "clarify": plan.graph["goal"], "discover": {"status": "ok", "findings": [], "excluded_columns": plan.graph["excluded_columns"]}}})

    def _finish(self, state: RunState) -> dict:
        with self._sessions() as db, db.begin():
            run = self._open(db, state)
            run.status, run.ended_at, run.current_stage = "completed", _now(), None
            run.message = state.get("outcome")
        return {}

    def _open(self, db: Session, state: RunState) -> Run:
        """Lock the run. Pause if it was stopped, or a question was asked, in the meantime."""
        run = lock_run(db, UUID(state["run_id"]))
        if run.status in STOPPED or run.status in WAITING:
            interrupt({"stopped": run.status})
        return run


def _now() -> datetime:
    return datetime.now(timezone.utc)
