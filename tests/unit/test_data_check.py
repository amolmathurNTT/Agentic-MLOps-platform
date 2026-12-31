import pytest

from backend.agents.registry import JOBS
from backend.agents.supervisor.answers import Goal
from backend.integrations.base import Column, ColumnProfile, CommonValue, TableProfile, TableSchema
from backend.runtime.data_check import DataRequirements, assess

NEED = DataRequirements(min_rows=500, min_rows_per_class=50, max_missing_target=0.2)


def check(problem="binary_classification", rows=1000, nulls=0, kind="integer", distinct=None, **counts):
    goal = Goal(objective="o", table="t", target_column="y", problem_type=problem, error_costs="", assumptions=[],
                metric="mae" if problem == "regression" else "f1")
    target = ColumnProfile(name="y", nulls=nulls, distinct=len(counts) if distinct is None else distinct,
                           common_values=[CommonValue(value=k, count=n) for k, n in counts.items()])
    schema = TableSchema(table="t", columns=[Column(name="y", type=kind, nullable=True, primary_key=False)])
    return assess(goal, schema, TableProfile(table="t", rows=rows, columns=[target]), NEED)


@pytest.mark.parametrize("facts", [
    dict(yes=250, no=750), dict(yes=50, no=450, rows=500), dict(yes=200, no=600, nulls=200),
    dict(problem="multiclass_classification", a=400, b=300, c=300),
    dict(problem="regression", distinct=900, kind="numeric(10,2)")])
def test_good_data_passes(facts):
    result = check(**facts)
    assert result.sufficient and result.reasons == []


@pytest.mark.parametrize("facts, reason", [
    (dict(yes=100, no=399, rows=499), "Only 499 rows"),
    (dict(yes=100, no=600, nulls=300), "empty in 30%"),
    (dict(no=1000), "same value in every row"),
    (dict(distinct=0, rows=0), "Only 0 rows"),
    (dict(yes=49, no=951), "Only 49 rows have the outcome 'yes'"),
    (dict(no=995, distinct=2), "too rare: together they have 5 rows"),
    (dict(a=300, b=300, c=400), "needs exactly 2"),
    (dict(problem="multiclass_classification", distinct=900), "900 different values"),
    (dict(problem="regression", distinct=900, kind="text"), "not a number"),
    (dict(problem="regression", distinct=900, kind="integer[]"), "not a number")])
def test_poor_data_is_explained(facts, reason):
    result = check(**facts)
    assert not result.sufficient and reason in " ".join(result.reasons)


def test_the_metric_must_fit_the_problem():
    with pytest.raises(ValueError, match="must be one of mae"):
        Goal(objective="o", table="t", target_column="y", problem_type="regression", metric="f1", error_costs="", assumptions=[])


def test_every_job_has_a_prompt_and_a_shipped_configuration():
    assert all(len(job.prompt.text) > 200 for job in JOBS.values())
    assert DataRequirements.load().min_rows > 0
