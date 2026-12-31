"""Judges the best model and explains it to the user."""
from backend.agents.base import Facts, Job
from backend.integrations.base import ConnectorError

from .answers import EvaluationSummary


def check_evaluation(result: EvaluationSummary, facts: Facts) -> None:
    measured = facts.task_input["measured"] if result.status != "blocked" and result.recommend else None
    if measured and not measured["good_enough"]:
        failed = [name.replace("_", " ") for name, passed in measured["checks"].items() if not passed]
        raise ConnectorError(f"This model cannot be recommended. Not met: {', '.join(failed)}.")


JOBS = (Job("evaluate", "evaluation", EvaluationSummary, ("query",), check_evaluation),)
