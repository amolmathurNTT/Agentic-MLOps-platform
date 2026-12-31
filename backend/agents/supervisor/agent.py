"""Agrees the goal with the user, proposes the plan, and advises on retraining."""
from pydantic import BaseModel

from backend.agents.base import Facts, Finding, Job, StageSummary
from backend.integrations.base import ConnectorError
from backend.runtime import catalog

from .answers import Clarified, Goal, PlanDraft, RetrainAdvice


def goal_or_blocked(answer: Clarified) -> BaseModel:
    return answer.goal or StageSummary(status="blocked", findings=[Finding(kind="other", detail=answer.cannot_start)],
                                       recommendations=[], open_questions=[])


def check_goal(result: Goal | StageSummary, facts: Facts) -> None:
    if not isinstance(result, Goal):
        return
    roles = [result.target_column, result.entity_column, result.time_column]
    named = [column for column in roles if column is not None]
    facts.must_have(named, result.table)
    if len(set(named)) < len(named):
        raise ConnectorError("target_column, entity_column and time_column must be different columns.")


def check_plan(result: PlanDraft, facts: Facts) -> None:
    catalog.build(result)


JOBS = (
    Job("clarify", "supervisor.clarify", Clarified, ("list_tables", "get_schema", "ask_user"), check_goal, goal_or_blocked),
    Job("plan", "supervisor.plan", PlanDraft, ("list_tables", "get_schema"), check_plan),
    Job("propose", "supervisor.retrain", RetrainAdvice),
)
