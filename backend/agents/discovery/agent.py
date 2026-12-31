"""Looks at the data: what is in it, and which columns must not be used."""
from backend.agents.base import Facts, Job
from backend.agents.supervisor.answers import Goal
from backend.integrations.base import ConnectorError

from .answers import DataFindings, ValidationSummary


def check_findings(result: DataFindings, facts: Facts) -> None:
    goal = Goal.model_validate(facts.task_input["earlier_stages"]["clarify"])
    facts.must_have([*result.excluded_columns, *(f.column for f in result.findings if f.column)], goal.table)
    if goal.target_column in result.excluded_columns:
        raise ConnectorError(f"'{goal.target_column}' is the column to predict, so it cannot be excluded.")


def check_validation(result: ValidationSummary, facts: Facts) -> None:
    if result.status == "blocked":
        return  # the run stops here, so there is nothing more to check
    data, report = facts.records.facts(facts.run_id), facts.do("validate")["report"]
    present = {column["column"] for column in report["columns"]}
    if unknown := [c for c in result.excluded_columns if c not in present]:
        raise ConnectorError(f"These columns are not in use: {', '.join(unknown)}. In use: {', '.join(sorted(present))}.")
    if data.goal.time_column in result.excluded_columns:
        raise ConnectorError(f"'{data.goal.time_column}' is needed to divide the data by time, so it cannot be excluded.")
    # What breaks the limits in the approved plan is left out, whatever the agent says.
    result.excluded_columns = sorted({*result.excluded_columns, *report["not_used"]})
    if present <= set(result.excluded_columns):
        raise ConnectorError("No columns would be left to learn from. Exclude fewer, or use the status 'blocked'.")


JOBS = (
    Job("discover", "discovery", DataFindings, ("list_tables", "get_schema", "profile", "sample"), check_findings),
    Job("validate", "discovery.validate", ValidationSummary, ("validate",), check_validation),
)
