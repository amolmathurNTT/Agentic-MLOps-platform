import sys
from pathlib import Path

import pytest
import yaml

from backend.agents.supervisor.answers import PlanDraft
from backend.runtime.catalog import CATALOG, PlanError, build, for_supervisor
from backend.settings import ROOT

sys.path.insert(0, str(Path(__file__).parents[1] / "integration"))
from running import plan_draft  # noqa: E402


def make(change=None):
    return build(PlanDraft.model_validate(plan_draft(change)))


def setting(**values):
    return {"settings": [{"name": k, "value": v} for k, v in values.items()]}


def test_a_valid_plan_is_completed_from_the_catalog():
    stages = {s.key: s for s in make({"train": setting(algorithms="random_forest, linear", max_trials="5")})}
    assert list(stages) == list(CATALOG)
    assert stages["train"].settings == {"algorithms": ["random_forest", "linear"], "max_trials": 5}
    assert stages["split"].settings == {"test_share": 0.2}  # the default is filled in, so the user sees it
    assert [k for k, s in stages.items() if s.needs_approval] == ["deploy"]
    assert stages["split"].owner == "platform" and stages["train"].owner == "training"


def test_only_feature_engineering_can_be_left_out():
    assert "features" not in {s.key for s in make({"features": None, "train": {"depends_on": ["split"]}})}
    for key in set(CATALOG) - {"features"}:
        with pytest.raises(PlanError, match=f"missing: {key}|not in the plan: {key}"):
            make({key: None})


@pytest.mark.parametrize("change, message", [
    ({"train": {"depends_on": ["validate"]}}, "'train' must come after 'split'"),
    ({"train": {"depends_on": ["split"]}}, "'train' must come after 'features'"),
    ({"features": {"depends_on": ["validate"]}}, "'features' must come after 'split'"),
    ({"register": {"depends_on": ["train"]}}, "'register' must come after 'evaluate'"),
    ({"deploy": {"depends_on": []}}, "'deploy' must come after 'register'"),
    ({"snapshot": {"depends_on": ["monitor_setup"]}}, "in a circle"),
    ({"split": {"depends_on": ["split"]}}, "in a circle"),
    ({"train": {"depends_on": ["ghost"]}}, "not in the plan: ghost"),
    ({"run_sql": {}}, "Unknown stages: run_sql"),
    ({"split": setting(test_share="0.9")}, "Wrong settings for 'split': test_share"),
    ({"train": setting(algorithms="deep_learning")}, "Wrong settings for 'train': algorithms"),
    ({"train": setting(max_trials="100000")}, "max_trials"),
    ({"deploy": setting(skip_approval="true")}, "skip_approval"),
    ({"split": {"settings": [{"name": "test_share", "value": "0.2"}] * 2}}, "same setting twice")])
def test_plans_that_break_a_rule_are_explained(change, message):
    with pytest.raises(PlanError, match=message):
        make(change)


def test_a_stage_cannot_appear_twice():
    draft = plan_draft()
    draft["stages"].append(draft["stages"][0])
    with pytest.raises(PlanError, match="'snapshot' is in the plan twice"):
        build(PlanDraft.model_validate(draft))


def test_the_order_does_not_depend_on_how_the_llm_lists_the_stages():
    draft = plan_draft()
    draft["stages"].reverse()
    assert [s.key for s in build(PlanDraft.model_validate(draft))] == list(CATALOG)


def test_the_demo_plan_and_the_catalog_text_are_valid():
    script = yaml.safe_load((ROOT / "configs/fake_llm/churn.yaml").read_text(encoding="utf-8"))
    assert len(build(PlanDraft.model_validate(script["supervisor.plan.result"][0]["data"]))) == 9
    assert {s["key"] for s in for_supervisor()} == set(CATALOG)
