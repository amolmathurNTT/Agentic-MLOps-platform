"""Writing, approving and changing the plan."""
import json

import pytest
from running import GOAL, GOOD, get_run, get_task, plan_draft
from sqlalchemy import select

from backend.db.models import AuditLog, Plan
from backend.guardrails import budgets
from backend.guardrails.approvals import ApprovalError, lock_run, pending
from backend.guardrails.budgets import Budget
from backend.guardrails.policy import Policy, authorize
from backend.runtime import runs


@pytest.fixture
def planned(world):
    """A run that waits for approval of its plan."""
    def make(script=GOOD):
        run_id = world.start(script, goal=GOAL, plan=False)
        run = world.go(run_id)
        assert run.status == "awaiting_plan_approval", (run.status, get_task(world.sessions, run_id, "plan").error)
        return run_id
    return make


def asked(world, run_id):
    with world.sessions() as db:
        [approval] = [a for a in pending(db) if a.run_id == run_id and a.kind == "plan"]
        return approval


def answer(world, run_id, approve, comment=""):
    return runs.answer(world.env, world.sessions, asked(world, run_id).id, approve, "amy", comment)


def may_run_code(world, run_id):
    with world.sessions.begin() as db:
        return authorize(db, Policy.load(), lock_run(db, run_id), "agent:training", "run_code", {}, "T2").decision == "allow"


def plans(world, run_id):
    with world.sessions() as db:
        return db.scalars(select(Plan).where(Plan.run_id == run_id).order_by(Plan.version)).all()


def test_the_user_sees_everything_and_approval_unlocks_the_work(world, planned):
    run_id = planned()
    shown = asked(world, run_id).requested_payload
    assert shown["version"] == 1 and shown["graph"]["goal"] == GOAL
    assert shown["graph"]["excluded_columns"] == ["cancel_date"] and len(shown["graph"]["stages"]) == 9
    assert not may_run_code(world, run_id)
    answer(world, run_id, True)
    assert world.go(run_id).status == "completed"
    [plan] = plans(world, run_id)
    assert plan.approved_by == "user:amy" and plan.graph == shown["graph"]


def test_the_plan_is_required_for_running_code(world, planned):
    run_id = planned()
    answer(world, run_id, True)
    assert may_run_code(world, run_id)


def test_a_rejection_with_a_comment_gives_a_new_version(world, planned):
    run_id = planned()
    world.script = {**GOOD, "supervisor.plan.result": [{"data": plan_draft({"train": {"settings": [{"name": "max_trials", "value": "5"}]}})}]}
    answer(world, run_id, False, "Use fewer trials")
    world.seen.clear()
    assert world.go(run_id).status == "awaiting_plan_approval"
    seen = json.loads(world.seen[0][1][1])
    assert seen["user_feedback"] == "Use fewer trials" and len(seen["previous_plan"]["stages"]) == 9
    assert asked(world, run_id).requested_payload["version"] == 2 and not may_run_code(world, run_id)
    answer(world, run_id, True)
    assert world.go(run_id).status == "completed"
    first, second = plans(world, run_id)
    trials = [next(s for s in p.graph["stages"] if s["key"] == "train")["settings"]["max_trials"] for p in (first, second)]
    assert trials == [20, 5] and first.approved_at is None and second.approved_at is not None


def test_a_rejection_without_a_comment_cancels_the_run(world, planned):
    run_id = planned()
    answer(world, run_id, False, "  ")
    run = world.go(run_id)
    assert (run.status, run.message) == ("cancelled", "You rejected the plan.") and run.ended_at is not None


def test_planning_stops_after_five_versions(world, planned):
    run_id = planned()
    for version in range(1, 6):
        assert asked(world, run_id).requested_payload["version"] == version
        answer(world, run_id, False, "Not yet")
        run = world.go(run_id)
    assert (run.status, run.message) == ("cancelled", "5 plans were rejected.") and len(plans(world, run_id)) == 5


def test_a_plan_that_breaks_a_rule_never_reaches_the_user(world):
    bad = {**GOOD, "supervisor.plan.result": [{"data": plan_draft({"evaluate": None, "register": {"depends_on": ["train"]}})}]}
    run_id = world.start(bad, goal=GOAL, plan=False)
    assert world.go(run_id).status == "halted" and plans(world, run_id) == []
    task = get_task(world.sessions, run_id, "plan")
    assert "Mandatory stages are missing: evaluate" in task.error
    assert "Mandatory stages are missing: evaluate" in world.seen[-1][1][1]  # the retry was told why


def test_the_agent_gets_the_catalog_and_the_facts(world, planned):
    planned()
    task = next(json.loads(m[1]) for t, m in world.seen if t == "supervisor.plan")
    assert [s["key"] for s in task["stage_catalog"]][0] == "snapshot"
    assert task["earlier_stages"]["check_data"]["rows"] == 5000


def test_a_budget_stop_does_not_lose_the_open_plan(world, planned):
    run_id = planned()
    with world.sessions.begin() as db:
        budgets.spend(db, Budget(cost_limit=5, step_limit=50), lock_run(db, run_id), cost=6)
        budget = next(a.id for a in pending(db) if a.run_id == run_id and a.kind == "budget")
    runs.answer(world.env, world.sessions, budget, True, "amy")
    assert world.go(run_id).status == "awaiting_plan_approval" and len(plans(world, run_id)) == 1
    answer(world, run_id, True)
    assert world.go(run_id).status == "completed"


def test_a_crash_after_a_rejection_does_not_skip_or_repeat_a_version(world, planned, monkeypatch):
    run_id = planned()
    answer(world, run_id, False, "Change it")
    graph = world.worker._graph
    ask = graph._ask_for_changes

    def crash(*args):
        monkeypatch.undo()
        ask(*args)
        raise RuntimeError("crash before the commit")
    monkeypatch.setattr(graph, "_ask_for_changes", crash)
    assert world.go(run_id).status == "awaiting_plan_approval"
    assert [p.version for p in plans(world, run_id)] == [1, 2]


def test_comments_are_checked_and_logged(world, planned):
    run_id = planned()
    with pytest.raises(ApprovalError, match="at most 2000"):
        answer(world, run_id, False, "x" * 2001)
    answer(world, run_id, False, "Shorter\0 please")
    with world.sessions() as db:
        entry = db.scalar(select(AuditLog).where(AuditLog.action == "approval.rejected", AuditLog.detail["run_id"].astext == str(run_id)))
    assert entry.detail["comment"] == "Shorter please" and get_run(world.sessions, run_id).status == "queued"
