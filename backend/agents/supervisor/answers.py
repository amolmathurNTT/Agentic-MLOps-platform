from typing import Literal

from pydantic import BaseModel, model_validator

METRICS = {
    "binary_classification": ("average_precision", "roc_auc", "f1", "recall", "precision", "accuracy"),
    "multiclass_classification": ("f1", "accuracy"),
    "regression": ("mae", "rmse", "r2"),
}


class Goal(BaseModel):
    """What the user wants, agreed with the user."""
    objective: str
    table: str
    target_column: str
    entity_column: str | None = None  # identifies a row, for example a customer number
    time_column: str | None = None    # when set, the data is split by time
    problem_type: Literal["binary_classification", "multiclass_classification", "regression"]
    metric: Literal["average_precision", "roc_auc", "f1", "recall", "precision", "accuracy", "mae", "rmse", "r2"]
    minimum_quality: float | None = None  # value of the metric that the user needs
    error_costs: str                  # which mistake is worse, in the user's words
    assumptions: list[str]            # anything the user did not say

    @model_validator(mode="after")
    def metric_fits(self):
        if self.metric not in METRICS[self.problem_type]:
            raise ValueError(f"metric for {self.problem_type} must be one of {', '.join(METRICS[self.problem_type])}")
        return self


class Clarified(BaseModel):
    """The supervisor's answer: a goal, or why there cannot be one. Without a way to say no, it would have to guess."""
    goal: Goal | None
    cannot_start: str | None = None  # for the user, in plain words. Only if there is no goal

    @model_validator(mode="after")
    def one_of_both(self):
        if (self.goal is None) != bool(self.cannot_start and self.cannot_start.strip()):
            raise ValueError("give either a goal, or the reason in cannot_start")
        return self


class Setting(BaseModel):
    name: str
    value: str


class PlanStage(BaseModel):
    key: str
    depends_on: list[str]
    settings: list[Setting]
    description: str


class PlanDraft(BaseModel):
    """The supervisor's proposal. runtime/catalog.py checks it and adds owners and approval rules."""
    stages: list[PlanStage]
    rationale: str


class RetrainAdvice(BaseModel):
    retrain: bool
    summary: str  # for the user, in plain words
