"""Decides whether the data can support the goal, from measured facts only."""
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from backend.agents.supervisor.answers import Goal
from backend.integrations.base import CommonValue, TableProfile, TableSchema
from backend.settings import ROOT

NUMBERS = ("smallint", "integer", "bigint", "real", "double precision", "numeric")


class DataRequirements(BaseModel):
    model_config = ConfigDict(extra="forbid")
    min_rows: int = Field(gt=0)
    min_rows_per_class: int = Field(ge=10)  # profiles do not show smaller groups
    max_missing_target: float = Field(ge=0, lt=1)

    @classmethod
    def load(cls, path: Path = ROOT / "configs" / "data_requirements.yaml") -> "DataRequirements":
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


class DataCheck(BaseModel):
    sufficient: bool
    reasons: list[str]        # empty if sufficient
    rows: int
    rows_with_target: int
    classes: list[CommonValue]


def assess(goal: Goal, schema: TableSchema, profile: TableProfile, need: DataRequirements) -> DataCheck:
    name = goal.target_column
    target = next(c for c in profile.columns if c.name == name)
    known, reasons = profile.rows - target.nulls, []
    if known < need.min_rows:
        reasons.append(f"Only {known} rows have a value for '{name}'. At least {need.min_rows} are needed.")
    if profile.rows and target.nulls / profile.rows > need.max_missing_target:
        reasons.append(f"'{name}' is empty in {target.nulls / profile.rows:.0%} of the rows. "
                       f"At most {need.max_missing_target:.0%} is accepted.")
    if target.distinct < 2:
        reasons.append(f"'{name}' has the same value in every row, so there is nothing to learn.")
    elif goal.problem_type == "regression":
        kind = next(c.type for c in schema.columns if c.name == name)
        if not kind.startswith(NUMBERS) or kind.endswith("[]"):
            reasons.append(f"'{name}' is not a number, so an amount cannot be predicted from it.")
    else:
        reasons += _class_problems(goal, target.distinct, target.common_values, known, need)
    classes = [] if goal.problem_type == "regression" else target.common_values
    return DataCheck(sufficient=not reasons, reasons=reasons, rows=profile.rows, rows_with_target=known, classes=classes)


def _class_problems(goal: Goal, distinct: int, common: list[CommonValue], known: int, need: DataRequirements) -> list[str]:
    name = goal.target_column
    if goal.problem_type == "binary_classification" and distinct != 2:
        return [f"'{name}' has {distinct} different values, but a yes/no prediction needs exactly 2."]
    if distinct > 20:
        return [f"'{name}' has {distinct} different values. At most 20 are supported."]
    problems = [f"Only {c.count} rows have the outcome '{c.value}'. At least {need.min_rows_per_class} are needed."
                for c in common if c.count < need.min_rows_per_class]
    hidden = distinct - len(common)  # too rare to be shown in a profile
    if hidden > 0:
        problems.append(f"{hidden} of the outcomes in '{name}' are too rare: together they have "
                        f"{known - sum(c.count for c in common)} rows. At least {need.min_rows_per_class} each are needed.")
    return problems
