"""What a run has agreed and done so far, read from Postgres. Cannot start any work."""
import re
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.agents.supervisor.answers import Goal
from backend.db.models import Plan, Project, Request, Run, StageExecution, Trial
from backend.integrations.base import ConnectorError


class LabError(ConnectorError):
    """The request does not fit the plan or the state of the run."""


class RunFacts(BaseModel):
    """What was agreed and done so far in a run."""
    run_id: UUID
    project_id: UUID
    project: str
    goal: Goal
    excluded: list[str]
    settings: dict[str, dict[str, Any]]  # per stage, from the approved plan
    results: dict[str, Any]              # per finished stage

    def result(self, stage: str) -> dict:
        if stage not in self.results:
            raise LabError(f"The stage '{stage}' is not finished yet.")
        return self.results[stage]

    @property
    def model_name(self) -> str:
        """Also part of a web address, and MLflow does not accept every character."""
        return re.sub(r"[^\w.-]", "_", f"{self.project}.{self.goal.table}.{self.goal.target_column}")

    @property
    def feature_code(self) -> str:
        return self.results.get("features", {}).get("code", "")


class Records:
    def __init__(self, sessions: sessionmaker[Session]):
        self._sessions = sessions

    def facts(self, run_id: UUID) -> RunFacts:
        with self._sessions() as db:
            plan = db.scalar(select(Plan).where(Plan.run_id == run_id).order_by(Plan.version.desc()).limit(1))
            if plan is None or plan.approved_at is None:
                raise LabError("The current plan has not been approved.")
            project = db.scalars(select(Project).join(Request).join(Run).where(Run.id == run_id)).one()
            results = {e.stage_key: e.result for e in db.scalars(select(StageExecution).where(
                StageExecution.run_id == run_id, StageExecution.status == "succeeded"))}
        return RunFacts(run_id=run_id, project_id=project.id, project=project.name, goal=Goal.model_validate(plan.graph["goal"]),
                        excluded=plan.graph["excluded_columns"], results=results,
                        settings={s["key"]: s["settings"] for s in plan.graph["stages"]})

    def trials(self, run_id: UUID) -> list[Trial]:
        with self._sessions() as db:
            return list(db.scalars(select(Trial).where(Trial.run_id == run_id).order_by(Trial.created_at, Trial.name)))
