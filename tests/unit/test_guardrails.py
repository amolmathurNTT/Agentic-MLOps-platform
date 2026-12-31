import math

import pytest

from backend.guardrails.audit import clean
from backend.guardrails.budgets import Budget
from backend.guardrails.policy import Policy
from backend.integrations import registry


def test_shipped_policy_and_budget_are_valid():
    policy, budget = Policy.load(), Budget.load()
    assert {"deploy", "promote", "rollback", "start_retrain"} == {t for t, tier in policy.tools.items() if tier == "T4"}
    assert budget.cost_limit > 0
    offered = {spec.name for entry in registry.catalog() for spec in registry.get(entry.impl).describe()}
    assert offered <= set(policy.tools)


@pytest.mark.parametrize("agents, message", [
    ({"training": ["deploy"]}, "changes production"), ({"training": ["typo"]}, "no tier")])
def test_unsafe_policy_files_are_rejected(agents, message):
    with pytest.raises(ValueError, match=message):
        Policy(tools={"deploy": "T4"}, agents=agents)


def test_text_from_an_llm_is_made_storable():
    assert clean({"a\0": ["x\0y", "\ud800", math.nan, 1.5, None, True]}) == {"a": ["xy", "?", "nan", 1.5, None, True]}
