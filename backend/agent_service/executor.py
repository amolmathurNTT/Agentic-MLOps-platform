"""Runs one agent task from start to end. Nothing is kept between tasks: all that matters is in Postgres."""
import json
import logging
import threading
import time
from collections.abc import Callable
from uuid import UUID

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import tools_condition
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from backend.agents.base import Facts
from backend.agents.registry import JOBS
from backend.db.models import AgentEvent, AgentTask, Request, Run
from backend.guardrails import audit, budgets
from backend.guardrails.approvals import STOPPED, lock_run, questions
from backend.guardrails.budgets import Budget
from backend.guardrails.policy import Policy
from backend.integrations import service
from backend.integrations.base import ConnectorError, ToolSpec
from backend.llm import LLMConfigError, LLMError, LLMProvider, Usage
from backend.llm.base import check_stop_reason
from backend.runtime import jobs
from backend.runtime.catalog import PlanError
from backend.runtime.commands import Commands, Interrupted
from backend.runtime.records import Records
from backend.runtime.tasks import fail
from backend.settings import Settings
from backend.tools.client import CallContext, GuardedTools, LocalToolClient, ToolResult

log = logging.getLogger(__name__)
REPEATS = 3         # the same call with the same result, so many times in a row
NEARLY_DONE = 5     # tell the agent when it has so many LLM calls left


class Paused(Interrupted):
    """The run needs the user, or was stopped. The task starts afresh when the run continues."""


class Replaced(Interrupted):
    """This attempt was given up on and may no longer write anything."""


class TaskFailed(Interrupted):
    """The attempt failed. The message is shown to the user and to the next attempt."""


def as_llm_tools(specs: list[ToolSpec]) -> list[dict]:
    return [{"name": s.name, "description": s.description, "input_schema": s.inputSchema} for s in specs]


class TaskExecutor:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session], provider: Callable[[], LLMProvider]):
        self._settings, self._sessions, self._provider = settings, sessions, provider

    def claim(self, task_id: UUID) -> int | None:
        """Take a waiting task and return the attempt number. None if it is taken, finished or unknown."""
        with self._sessions.begin() as db:
            run_id = db.scalar(select(AgentTask.run_id).where(AgentTask.id == task_id))
            if run_id is None or lock_run(db, run_id).status in STOPPED:
                return None
            return db.scalar(update(AgentTask).where(AgentTask.id == task_id, AgentTask.status == "queued").values(
                status="running", attempt=AgentTask.attempt + 1, heartbeat_at=func.now()).returning(AgentTask.attempt))

    def run(self, task_id: UUID, attempt: int) -> None:
        with self._sessions() as db:
            task = db.get_one(AgentTask, task_id)
        done = threading.Event()
        try:
            budget = Budget.load()
            threading.Thread(target=self._beat, args=[task_id, attempt, done, budget.task_minutes * 60], daemon=True).start()
            result = _Attempt(self, task, attempt, budget).work()
            self._close(task, attempt, lambda t: self._succeed(t, result))
        except Paused:
            self._close(task, attempt, lambda t: setattr(t, "status", "queued"))
        except Replaced:
            log.info("task %s: attempt %s was replaced", task_id, attempt)
            return
        except (LLMError, LLMConfigError, TaskFailed) as error:
            self._fail(task, attempt, str(error))
        except Exception:
            log.exception("task %s failed", task_id)
            self._fail(task, attempt, "Internal error in the agent service. See its log.")
        finally:
            done.set()
        jobs.enqueue(self._settings, self._sessions, task.run_id)

    def alive(self, task_id: UUID, attempt: int) -> bool:
        """Show a sign of life. False if this attempt was replaced."""
        with self._sessions.begin() as db:
            return db.execute(update(AgentTask).where(
                AgentTask.id == task_id, AgentTask.attempt == attempt, AgentTask.status == "running",
            ).values(heartbeat_at=func.now())).rowcount == 1

    def _beat(self, task_id: UUID, attempt: int, done: threading.Event, seconds: float) -> None:
        """Keeps the task alive during long LLM calls. Stops at the time limit, so that a stuck task is replaced."""
        deadline = time.monotonic() + seconds
        while not done.wait(self._settings.heartbeat_seconds) and time.monotonic() < deadline:
            try:
                if not self.alive(task_id, attempt):
                    return
            except Exception as error:
                log.warning("heartbeat failed: %s", error)

    def _close(self, task: AgentTask, attempt: int, change: Callable[[AgentTask], None]) -> None:
        """Apply the outcome, unless another attempt has taken over."""
        with self._sessions.begin() as db:
            lock_run(db, task.run_id)
            current = db.get_one(AgentTask, task.id)
            if current.attempt == attempt and current.status == "running":
                current.heartbeat_at = None
                change(current)

    def _succeed(self, task: AgentTask, result: dict) -> None:
        task.status, task.result, task.error = "succeeded", audit.clean(result), None

    def _fail(self, task: AgentTask, attempt: int, error: str) -> None:
        error = audit.clean(error)
        self._close(task, attempt, lambda t: fail(t, error))
        with self._sessions.begin() as db:
            db.add(AgentEvent(run_id=task.run_id, agent=task.agent, kind="error", payload={"error": error, "attempt": attempt}))


class _Attempt:
    """The conversation of one attempt."""

    def __init__(self, executor: TaskExecutor, task: AgentTask, attempt: int, budget: Budget):
        self._executor, self._task, self._attempt, self._budget = executor, task, attempt, budget
        self._sessions, self._job = executor._sessions, JOBS[task.stage_key]
        self._prompt = self._job.prompt  # once: a file that changes meanwhile counts from the next attempt
        self._context = CallContext(run_id=task.run_id, agent=task.agent, task_id=task.id, tools=self._job.tools)
        self._llm = executor._provider()
        self._commands = Commands(executor._settings, self._sessions, task.run_id, task.id, attempt, self._check)
        self._tools = GuardedTools(LocalToolClient(executor._settings, self._sessions, self._commands), self._sessions, Policy.load(), budget)
        self._deadline = time.monotonic() + budget.task_minutes * 60
        self._specs = as_llm_tools(self._tools.specs(self._context))  # once: they must not change during a conversation
        self._calls, self._last, self._same = 0, None, 0

    def work(self) -> dict:
        with self._sessions.begin() as db:
            db.execute(update(AgentTask).where(AgentTask.id == self._task.id, AgentTask.attempt == self._attempt)
                       .values(prompt=self._prompt.reference))
        model = self._llm.chat_model(self._job.name)
        if self._specs:
            model = model.bind_tools(self._specs)

        def think(state: MessagesState) -> dict:
            self._check()
            if self._calls >= self._budget.task_llm_calls:
                raise TaskFailed(f"The agent did not finish within {self._budget.task_llm_calls} LLM calls.")
            self._calls += 1
            reply = model.invoke(state["messages"])
            self._record(reply, Usage.of(reply))
            check_stop_reason(reply)
            return {"messages": [reply]}

        def use_tools(state: MessagesState) -> dict:
            return {"messages": [self._use_tool(call) for call in state["messages"][-1].tool_calls]}

        graph = StateGraph(MessagesState)
        graph.add_node("think", think)
        graph.add_node("tools", use_tools)
        graph.add_edge(START, "think")
        graph.add_conditional_edges("think", tools_condition)
        graph.add_edge("tools", "think")
        loop, messages = graph.compile(), self._opening()
        for left in range(self._budget.task_corrections, -1, -1):
            messages = loop.invoke({"messages": messages}, {"recursion_limit": 2 * self._budget.task_llm_calls + 2})["messages"]
            result, messages, problem = self._hand_over(messages)
            if problem is None:
                return result
            if left:  # in the same conversation, so what the agent has learned is not lost
                self._event("error", {"error": problem, "attempt": self._attempt})
                messages.append(HumanMessage(f"{problem}\nCorrect it. You may use your tools again."))
        raise TaskFailed(problem)

    def _opening(self) -> list:
        with self._sessions() as db:
            answers = [{"question": q.text, "answer": q.answer} for q in questions(db, self._task.run_id) if q.answer]
        task = json.dumps({**self._task.input, "answers_from_user": answers}, ensure_ascii=False)
        if self._task.error:
            task += f"\n\nAn earlier attempt failed with this error. Avoid it: {self._task.error}"
        return [SystemMessage(self._prompt.text), HumanMessage(task)]

    def _hand_over(self, messages: list) -> tuple[dict, list, str | None]:
        """The result, the conversation so far, and why the result is not accepted."""
        self._check()
        ask = [*messages, HumanMessage("Now hand over your result in the required format.")]
        try:
            answer, usage, messages = self._llm.converse_typed(f"{self._job.name}.result", ask, self._job.result, self._specs)
        except LLMError as error:
            self._charge(error.usage or Usage(), "error", {"error": str(error)})
            raise
        result = self._job.hand_over(answer)
        self._charge(usage, "handoff", result.model_dump(mode="json"))
        with self._sessions() as db:
            project = db.scalar(select(Request.project_id).join(Run).where(Run.id == self._task.run_id))
        try:
            with self._sessions() as db:
                source = service.open_data_source(self._executor._settings, db, project)
            facts = Facts(self._task.input, source, Records(self._sessions), self._task.run_id, self._commands.do)
            self._job.check(result, facts)
        except (ConnectorError, PlanError) as error:
            return {}, messages, f"The result was not accepted: {error}"
        return result.model_dump(mode="json"), messages, None

    def _use_tool(self, call: dict) -> ToolMessage:
        self._check()
        self._event("tool_call", {"tool": call["name"], "args": call["args"]})
        result = self._tools.call(call["name"], call["args"], self._context)
        # The outcome only: returned data may hold real rows.
        self._event("tool_result", {"tool": call["name"], "status": result.status, "message": result.message})
        if result.status in ("needs_approval", "needs_answer", "halted"):
            raise Paused
        text = _as_text(result, self._budget.tool_result_chars) + self._advice(call, result)
        return ToolMessage(text, tool_call_id=call["id"], status="success" if result.status == "ok" else "error")

    def _advice(self, call: dict, result: ToolResult) -> str:
        """What the agent cannot see by itself: that it goes in circles, or is about to be stopped."""
        this = (call["name"], json.dumps(call["args"], sort_keys=True), result.status, json.dumps(result.content, sort_keys=True), result.message)
        self._same = self._same + 1 if this == self._last else 1
        self._last, notes = this, []
        if self._same >= REPEATS:
            notes.append(f"This is the same call with the same result, {self._same} times in a row. Use what you have, or do something else.")
        if (left := self._budget.task_llm_calls - self._calls) <= NEARLY_DONE:
            notes.append(f"You have {left} steps left for this task. Finish with what you know, and say what is missing.")
        return "".join(f"\n[From the platform] {note}" for note in notes)

    def _check(self) -> None:
        if time.monotonic() > self._deadline:
            raise TaskFailed(f"The agent did not finish within {self._budget.task_minutes:g} minutes.")
        if not self._executor.alive(self._task.id, self._attempt):
            raise Replaced
        with self._sessions() as db:
            if db.scalar(select(Run.status).where(Run.id == self._task.run_id)) in STOPPED:
                raise Paused

    def _record(self, reply: AIMessage, usage: Usage) -> None:
        self._charge(usage, "thought_summary", {"text": str(reply.text)[:2000]})

    def _charge(self, usage: Usage, kind: str, payload: dict) -> None:
        """Save what an LLM call produced and cost. Stops the task if the run is over its budget."""
        cost = self._llm.cost(usage)
        with self._sessions.begin() as db:
            db.add(AgentEvent(run_id=self._task.run_id, agent=self._task.agent, kind=kind, payload=audit.clean(payload),
                              tokens_in=usage.input_tokens, tokens_out=usage.output_tokens, cost=cost))
            within = budgets.spend(db, self._budget, lock_run(db, self._task.run_id), cost=cost)
        if not within:
            raise Paused

    def _event(self, kind: str, payload: dict) -> None:
        with self._sessions.begin() as db:
            db.add(AgentEvent(run_id=self._task.run_id, agent=self._task.agent, kind=kind, payload=audit.clean(payload)))


def _as_text(result: ToolResult, limit: int = 40_000) -> str:
    if result.status != "ok":
        return result.message
    if result.from_user:
        return json.dumps(result.content, ensure_ascii=False)
    # Data cannot close the tag early and pass itself off as instructions.
    data = json.dumps(result.content, ensure_ascii=False).replace("<", "\\u003c")
    cut = f"\n[From the platform] Only the first {limit} of {len(data)} characters are shown." if len(data) > limit else ""
    return f"<tool_data>{data[:limit]}</tool_data>{cut}"
