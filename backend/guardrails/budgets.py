"""Cost and step limits for a run."""
from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from backend.db.models import Run
from backend.settings import ROOT

from . import approvals


class Budget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cost_limit: Decimal = Field(gt=0)
    step_limit: int = Field(gt=0)
    task_llm_calls: int = Field(default=40, gt=0)
    task_minutes: float = Field(default=60, gt=0)
    task_corrections: int = Field(default=2, ge=0)
    tool_result_chars: int = Field(default=40_000, ge=1000)

    @classmethod
    def load(cls, path: Path = ROOT / "configs" / "budgets.yaml") -> "Budget":
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def spend(db: Session, budget: Budget, run: Run, cost: float = 0, steps: int = 0) -> bool:
    """Add to the run's usage. Returns False if the run must stop. `run` must be locked.

    A tool call is counted before it runs, so the limit is never passed. The cost of an LLM call is only
    known afterwards, so a run can go over by at most the calls already in progress.
    """
    amount = Decimal(str(cost))
    if not amount.is_finite() or amount < 0 or steps < 0:
        raise ValueError(f"invalid usage: cost={cost}, steps={steps}")
    run.budget_used += amount
    if run.status in approvals.STOPPED:
        return False
    if run.budget_used <= run.budget_limit and run.steps_used + steps <= run.step_limit:
        run.steps_used += steps
        return True
    _halt(db, budget, run)
    return False


def _halt(db: Session, budget: Budget, run: Run) -> None:
    over_cost = run.budget_used > run.budget_limit
    usage = {
        "cost_used": run.budget_used, "cost_limit": run.budget_limit,
        "steps_used": run.steps_used, "step_limit": run.step_limit,
        # What the user is asked to agree to
        "new_cost_limit": run.budget_used + budget.cost_limit if over_cost else run.budget_limit,
        "new_step_limit": run.step_limit if over_cost else run.steps_used + budget.step_limit,
    }
    approvals.halt(db, run, "budget", usage)
