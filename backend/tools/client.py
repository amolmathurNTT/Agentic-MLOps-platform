"""The only path from agents to tools."""
import logging
from abc import ABC, abstractmethod
from typing import Any, Literal, NamedTuple
from uuid import UUID

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

import backend.integrations  # noqa: F401  (registers the connectors)
from backend.agents.registry import describe
from backend.agents.supervisor.tools import ASK_USER, AskInput
from backend.db.models import Connector, Request, Run
from backend.guardrails import approvals, audit, budgets
from backend.guardrails.approvals import lock_run
from backend.guardrails.budgets import Budget
from backend.guardrails.policy import Policy, authorize
from backend.integrations import registry, service
from backend.integrations.base import ConnectorError, ToolSpec
from backend.runtime.commands import Commands, Interrupted
from backend.settings import Settings

log = logging.getLogger(__name__)


class CallContext(BaseModel):
    """Who is calling. Set by the platform, never by the LLM."""
    run_id: UUID
    agent: str
    task_id: UUID | None = None
    tools: tuple[str, ...] | None = None  # what the current stage may use. None: everything the policy allows


class ToolResult(BaseModel):
    status: Literal["ok", "error", "denied", "needs_approval", "needs_answer", "halted"]
    content: dict[str, Any] | None = None
    message: str = ""
    approval_id: UUID | None = None
    from_user: bool = False  # the user's own words, not data


class BoundTool(NamedTuple):
    spec: ToolSpec
    connector_id: UUID | None  # None for the platform's own tools


class ToolClient(ABC):
    @abstractmethod
    def tools(self, db: Session, run: Run) -> dict[str, BoundTool]:
        """Tools available to this run."""

    @abstractmethod
    def call(self, tool: str, args: dict[str, Any], connector_id: UUID | None) -> dict[str, Any]:
        """Run a tool. Raises ConnectorError with a message that is safe to show to an agent."""


class LocalToolClient(ToolClient):
    """Calls connectors in this process. AgentCore Gateway replaces it in v3."""

    def __init__(self, settings: Settings, sessions: sessionmaker[Session], commands: Commands | None = None):
        """`commands` carries out the agents' own tools, which belong to a task."""
        self._settings, self._sessions, self._commands = settings, sessions, commands

    def tools(self, db: Session, run: Run) -> dict[str, BoundTool]:
        found = {spec.name: BoundTool(spec, None) for spec in describe()}
        for row in db.scalars(select(Connector).join(Request, Request.project_id == Connector.project_id)
                              .where(Request.id == run.request_id, Connector.status == "connected")):
            for spec in registry.get(row.impl).describe():
                if spec.name in found:
                    raise RuntimeError(f"two connected connectors offer the tool '{spec.name}'. v1 supports one per category")
                found[spec.name] = BoundTool(spec, row.id)
        return found

    def call(self, tool: str, args: dict[str, Any], connector_id: UUID | None) -> dict[str, Any]:
        if connector_id is None:
            if self._commands is None:
                raise RuntimeError(f"'{tool}' can only be used within a task")
            return self._commands.do(tool, **args)
        with self._sessions() as db:  # read again, so a change since the policy check still counts
            connector = service.open_connector(self._settings, db.get_one(Connector, connector_id))
        return connector.call(tool, args).model_dump(mode="json")


class GuardedTools:
    """What agents get: budget, policy and audit first, then the tool."""

    def __init__(self, client: ToolClient, sessions: sessionmaker[Session], policy: Policy, budget: Budget):
        self._client, self._sessions, self._policy, self._budget = client, sessions, policy, budget

    def specs(self, context: CallContext) -> list[ToolSpec]:
        """The tools to show this agent's LLM."""
        allowed = self._policy.agents.get(context.agent, [])
        with self._sessions() as db:
            found = self._client.tools(db, db.get_one(Run, context.run_id))
        specs = [bound.spec for bound in found.values()] + [ASK_USER]
        return [spec for spec in specs if spec.name in allowed and (context.tools is None or spec.name in context.tools)]

    def call(self, tool: str, args: dict[str, Any], context: CallContext) -> ToolResult:
        actor = f"agent:{context.agent}"
        # Committed before the tool runs. If this fails, nothing runs.
        with self._sessions() as db, db.begin():
            run = lock_run(db, context.run_id)
            if not budgets.spend(db, self._budget, run, steps=1):
                audit.record(db, actor, "tool.stopped", tool, run_id=run.id, task_id=context.task_id, args=args)
                return ToolResult(status="halted", message=f"The run is {run.status}. Stop working.")
            if context.tools is not None and tool not in context.tools:
                audit.record(db, actor, "policy.deny", tool, run_id=run.id, args=args, reason="Not part of this stage.")
                return ToolResult(status="denied", message=f"'{tool}' is not available in this stage.")
            bound = self._client.tools(db, run).get(tool)
            verdict = authorize(db, self._policy, run, actor, tool, args,
                                bound.spec.tier if bound else "T0",
                                db.get_one(Connector, bound.connector_id) if bound and bound.connector_id else None)
            if verdict.decision == "allow" and tool == ASK_USER.name:  # stays in the platform, also in v3
                return self._ask_user(db, run, args, context)
        if verdict.decision == "needs_approval":
            return ToolResult(status="needs_approval", message=verdict.reason, approval_id=verdict.approval_id)
        if verdict.decision == "deny":
            return ToolResult(status="denied", message=verdict.reason)
        if bound is None:
            return ToolResult(status="error", message=f"No connected connector offers '{tool}'.")

        try:
            result = ToolResult(status="ok", content=self._client.call(tool, args, bound.connector_id))
        except Interrupted:  # not a result: the task itself has to stop
            raise
        except ConnectorError as error:
            result = ToolResult(status="error", message=str(error))
        except Exception:  # details could hold internal information, so they go to the log only
            log.exception("tool %s failed", tool)
            result = ToolResult(status="error", message=f"'{tool}' failed because of an internal error.")
        with self._sessions() as db, db.begin():  # the outcome only, never the data
            audit.record(db, actor, f"tool.{result.status}", tool, run_id=context.run_id, task_id=context.task_id,
                         message=result.message)
        return result

    def _ask_user(self, db: Session, run: Run, args: dict[str, Any], context: CallContext) -> ToolResult:
        try:
            asked = approvals.ask(db, run, context.agent, AskInput.model_validate(args).questions)
        except ValidationError as error:
            return ToolResult(status="error", message=f"Wrong arguments for ask_user: {error.errors()[0]['msg']}")
        if asked is None:
            return ToolResult(status="error", message="No more questions are allowed in this run. Continue with what you "
                              "know, and list what you assume.")
        if any(q.answer is None for q in asked):
            return ToolResult(status="needs_answer", message="Waiting for the user.")
        return ToolResult(status="ok", from_user=True,
                          content={"answers": [{"question": q.text, "answer": q.answer} for q in asked]})
