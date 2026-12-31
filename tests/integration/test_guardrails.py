from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from backend.aws.bootstrap import DEMO_SECRET
from backend.db.engine import platform_engine
from backend.db.models import Approval, AuditLog, Connector, Plan, Project, Request, Run
from backend.guardrails import approvals, budgets
from backend.guardrails.approvals import ApprovalError, decide, lock_run
from backend.guardrails.budgets import Budget
from backend.guardrails.policy import PLATFORM, Policy, authorize
from backend.integrations import service
from backend.tools.client import CallContext, GuardedTools, LocalToolClient
from demo.seed import seed

BUDGET = Budget(cost_limit=5, step_limit=50)


@pytest.fixture(scope="module")
def sessions(settings):
    seed(settings)
    engine = platform_engine(settings)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def connector(settings, sessions):
    """A fresh project, so tests do not share connectors."""
    with sessions.begin() as db:
        project = Project(name=f"p-{datetime.now(timezone.utc).timestamp()}")
        db.add(project)
        db.flush()
        row = service.connect_with_secret(settings, db, project.id, "postgres", settings.name(DEMO_SECRET))
    assert row.status == "connected"
    return row


@pytest.fixture
def new_run(sessions, connector):
    def make(**values):
        with sessions.begin() as db:
            request = Request(project_id=connector.project_id, text="predict churn", status="open")
            db.add(request)
            db.flush()
            run = Run(request_id=request.id, started_by="user:amy", status="discovering",
                      **{"budget_limit": 5, "step_limit": 50, **values})
            db.add(run)
        return run.id
    return make


@pytest.fixture
def run_id(new_run):
    return new_run()


@pytest.fixture
def client(settings, sessions):
    return LocalToolClient(settings, sessions)


@pytest.fixture
def tools(client, sessions):
    return GuardedTools(client, sessions, Policy.load(), BUDGET)


@pytest.fixture
def act(tools, run_id):
    return lambda tool, args=None, agent="discovery", run=run_id: tools.call(
        tool, args or {}, CallContext(run_id=run, agent=agent))


@pytest.fixture
def answer(sessions):
    def give(approval_id, approve):
        with sessions.begin() as db:
            return decide(db, approval_id, approve, "amy")
    return give


def load(sessions, model, key):
    with sessions() as db:
        return db.get_one(model, key)


def actions(sessions, run_id):
    with sessions() as db:
        return [(a.actor, a.action, a.target) for a in db.scalars(
            select(AuditLog).where(AuditLog.detail["run_id"].astext == str(run_id)).order_by(AuditLog.id))]


ROWS = {"table": "customers", "n": 2}


# Tool calls

def test_metadata_is_allowed_and_audited(act, sessions, run_id):
    result = act("profile", {"table": "customers"})
    assert result.status == "ok" and result.content["rows"] == 5000
    assert actions(sessions, run_id) == [
        ("agent:discovery", "policy.allow", "profile"), ("agent:discovery", "tool.ok", "profile")]


@pytest.mark.parametrize("agent, tool", [
    ("supervisor", "profile"), ("discovery", "deploy"), ("stranger", "list_tables"), ("discovery", "made_up"),
    ("platform", "deploy"), ("discovery", "export"), ("discovery", "_session")])
def test_anything_not_granted_is_denied(act, sessions, run_id, agent, tool):
    assert act(tool, agent=agent).status == "denied"
    assert actions(sessions, run_id)[-1] == (f"agent:{agent}", "policy.deny", tool)


def test_agents_only_see_their_own_tools(tools, run_id):
    names = {agent: {s.name for s in tools.specs(CallContext(run_id=run_id, agent=agent))}
             for agent in ("supervisor", "discovery", "training")}
    assert names == {"supervisor": {"list_tables", "get_schema", "ask_user"}, "training": {"run_code", "fit", "query"},
                     "discovery": {"list_tables", "get_schema", "profile", "sample", "validate"}}


@pytest.mark.parametrize("tool, args", [
    ("get_schema", {}), ("get_schema", {"table": "x", "sql": "DROP"}), ("get_schema", {"table": "no\0such"}),
    ("list_tables", {"x": "\ud800"})])
def test_bad_arguments_give_the_agent_a_clear_error(act, tool, args):
    result = act(tool, args)
    assert result.status == "error" and "internal" not in result.message and result.message


def test_unexpected_failures_hide_details(act, client, monkeypatch, sessions, run_id):
    def broken(*_):
        raise RuntimeError("password=hunter2")
    monkeypatch.setattr(client, "call", broken)
    result = act("list_tables")
    assert result.status == "error" and "hunter2" not in result.message
    assert actions(sessions, run_id)[-1][1] == "tool.error"


def test_nothing_runs_if_the_audit_log_cannot_be_written(act, client, monkeypatch):
    ran = []
    monkeypatch.setattr(client, "call", lambda *_: ran.append(1))
    monkeypatch.setattr("backend.guardrails.audit.record", lambda *_, **__: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        act("list_tables")
    assert ran == []


def test_a_stricter_policy_file_wins(client, sessions, run_id):
    policy = Policy.load()
    strict = policy.model_copy(update={"tools": {**policy.tools, "profile": "T1"}})
    lax = policy.model_copy(update={"tools": {**policy.tools, "sample": "T0"}})
    context = CallContext(run_id=run_id, agent="discovery")
    for rules, tool in ((strict, "profile"), (lax, "sample")):
        result = GuardedTools(client, sessions, rules, BUDGET).call(tool, {"table": "customers"}, context)
        assert result.status == "needs_approval"


# Sampling approval

def test_sampling_waits_for_the_user_and_is_asked_once_per_connector(act, answer, sessions, run_id, new_run):
    first, again = act("sample", ROWS), act("sample", {"table": "customers", "n": 5})
    assert first.status == "needs_approval" and first.approval_id == again.approval_id
    assert load(sessions, Run, run_id).status == "awaiting_approval"
    answer(first.approval_id, True)
    assert load(sessions, Run, run_id).status == "queued"
    assert len(act("sample", ROWS).content["rows"]) == 2
    assert act("sample", ROWS, run=new_run()).status == "ok"
    assert ("user:amy", "approval.approved", "sampling") in actions(sessions, run_id)


def test_sampled_rows_never_reach_the_audit_log(act, answer, sessions, run_id):
    answer(act("sample", ROWS).approval_id, True)
    ids = [str(row["customer_id"]) for row in act("sample", ROWS).content["rows"]]
    with sessions() as db:
        details = [a.detail for a in db.scalars(select(AuditLog).where(AuditLog.detail["run_id"].astext == str(run_id)))]
    assert ids and not any("signup_date" in str(d) or "rows" in d for d in details)


def test_a_no_is_final_for_the_run_but_not_for_the_next(act, answer, new_run):
    answer(act("sample", ROWS).approval_id, False)
    assert act("sample", ROWS).status == "denied"
    assert act("sample", ROWS, run=new_run()).status == "needs_approval"


def test_the_latest_answer_wins_when_two_runs_ask(act, answer, new_run):
    first, second = new_run(), new_run()
    asked = [act("sample", ROWS, run=run).approval_id for run in (first, second)]
    answer(asked[0], True)
    answer(asked[1], False)
    assert act("sample", ROWS, run=second).status == "denied"
    assert act("sample", ROWS, run=first).status == "needs_approval"


def test_reconnecting_cancels_an_open_sampling_request(act, answer, settings, sessions, connector, run_id, config_for_demo):
    asked = act("sample", ROWS).approval_id
    with sessions.begin() as db:
        service.reconnect(settings, db, db.get_one(Connector, connector.id), config_for_demo)
    assert load(sessions, Run, run_id).status == "queued"
    with pytest.raises(ApprovalError, match="already rejected"):
        answer(asked, True)
    assert load(sessions, Connector, connector.id).sampling_approved is False
    renewed = act("sample", ROWS)
    assert renewed.status == "needs_approval" and renewed.approval_id != asked


@pytest.fixture
def config_for_demo(settings):
    return {"host": settings.postgres_host, "port": settings.postgres_port, "database": settings.source_db,
            "schema": "demo", "user": "source_reader", "password": settings.source_ro_password.get_secret_value()}


def test_reconnecting_withdraws_an_earlier_yes(act, answer, settings, sessions, connector, config_for_demo):
    answer(act("sample", ROWS).approval_id, True)
    with sessions.begin() as db:
        service.reconnect(settings, db, db.get_one(Connector, connector.id), config_for_demo)
    assert act("sample", ROWS).status == "needs_approval"


# Plans and platform actions

def check(sessions, run_id, actor, action, args=None, tier="T0"):
    with sessions.begin() as db:
        return authorize(db, Policy.load(), lock_run(db, run_id), actor, action, args or {}, tier)


def add_plan(sessions, run_id, version):
    with sessions.begin() as db:
        plan = Plan(run_id=run_id, version=version, graph={"stages": ["train"], "v": version})
        db.add(plan)
        db.flush()
        return approvals.request_plan(db, lock_run(db, run_id), plan).id


def test_code_runs_only_under_the_current_approved_plan(sessions, run_id, answer):
    assert check(sessions, run_id, "agent:training", "run_code").decision == "deny"
    first = add_plan(sessions, run_id, 1)
    assert load(sessions, Run, run_id).status == "awaiting_plan_approval"
    answer(first, True)
    assert check(sessions, run_id, "agent:training", "run_code").decision == "allow"
    second = add_plan(sessions, run_id, 2)
    assert check(sessions, run_id, "agent:training", "run_code").decision == "deny"
    answer(second, True)
    assert check(sessions, run_id, "agent:training", "run_code").decision == "allow"


def test_an_outdated_plan_cannot_be_approved(sessions, run_id, answer):
    first = add_plan(sessions, run_id, 1)
    add_plan(sessions, run_id, 2)
    with pytest.raises(ApprovalError, match="plan has changed"):
        answer(first, True)
    assert load(sessions, Approval, first).decision is None


def test_deploy_needs_approval_of_exactly_that_model(sessions, run_id, new_run, answer):
    asked = check(sessions, run_id, PLATFORM, "deploy", {"model": "churn", "version": 1})
    assert asked.decision == "needs_approval"
    answer(asked.approval_id, True)
    assert check(sessions, run_id, PLATFORM, "deploy", {"model": "churn", "version": 1}).decision == "allow"
    assert check(sessions, run_id, PLATFORM, "deploy", {"model": "churn", "version": 2}).decision == "needs_approval"
    assert check(sessions, new_run(), PLATFORM, "deploy", {"model": "churn", "version": 1}).decision == "needs_approval"


def test_a_tool_that_declares_itself_risky_is_kept_from_agents(sessions, run_id):
    assert check(sessions, run_id, "agent:discovery", "profile", tier="T4").decision == "deny"


# Answers

def test_an_answer_counts_once_even_when_two_arrive_together(act, sessions):
    asked = act("sample", ROWS).approval_id

    def give(approve):
        try:
            with sessions.begin() as db:
                return decide(db, asked, approve, "amy").decision
        except ApprovalError:
            return None
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(give, (True, False)))
    assert results.count(None) == 1 and load(sessions, Approval, asked).decision in results


def test_two_agents_asking_together_create_one_question(act, sessions, run_id):
    with ThreadPoolExecutor(4) as pool:
        asked = {r.approval_id for r in pool.map(lambda _: act("sample", ROWS), range(4))}
    assert len(asked) == 1 and load(sessions, Run, run_id).steps_used == 4


def test_ended_runs_accept_no_answers_and_no_calls(act, answer, sessions, run_id):
    asked = act("sample", ROWS).approval_id
    with sessions.begin() as db:
        lock_run(db, run_id).status = "cancelled"
    with pytest.raises(ApprovalError, match="already cancelled"):
        answer(asked, True)
    assert act("list_tables").status == "halted"
    with sessions() as db:
        assert asked not in [a.id for a in approvals.pending(db)]


# Budgets

def spend(sessions, run_id, cost):
    with sessions.begin() as db:
        return budgets.spend(db, BUDGET, lock_run(db, run_id), cost=cost)


def only_pending(sessions, run_id):
    with sessions() as db:
        [approval] = [a for a in approvals.pending(db) if a.run_id == run_id]
        return approval


def test_step_limit_halts_the_run_until_the_user_agrees(act, answer, sessions, new_run):
    run_id = new_run(step_limit=2)
    assert [act("list_tables", run=run_id).status for _ in range(4)] == ["ok", "ok", "halted", "halted"]
    assert load(sessions, Run, run_id).status == "halted"
    answer(only_pending(sessions, run_id).id, True)
    run = load(sessions, Run, run_id)
    assert (run.status, run.step_limit, run.steps_used, run.budget_limit) == ("queued", 52, 2, 5)
    assert act("list_tables", run=run_id).status == "ok"


def test_cost_limit_halts_and_no_ends_the_run(answer, sessions, run_id):
    assert spend(sessions, run_id, 5) is True  # exactly the limit is still fine
    assert spend(sessions, run_id, 0.01) is False
    assert spend(sessions, run_id, 1) is False  # a call already in progress is still counted
    assert load(sessions, Run, run_id).budget_used == Decimal("6.01")
    answer(only_pending(sessions, run_id).id, False)
    run = load(sessions, Run, run_id)
    assert run.status == "cancelled" and run.ended_at is not None


def test_parallel_spending_is_added_up_correctly(sessions, run_id):
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: spend(sessions, run_id, 0.1), range(20)))
    assert load(sessions, Run, run_id).budget_used == Decimal("2.0")


@pytest.mark.parametrize("cost", [-1, float("nan"), float("inf")])
def test_nonsense_costs_are_rejected(sessions, run_id, cost):
    with pytest.raises(ValueError):
        spend(sessions, run_id, cost)


def test_other_answers_do_not_restart_a_halted_run(act, answer, sessions, run_id):
    asked = act("sample", ROWS).approval_id
    spend(sessions, run_id, 6)
    answer(asked, True)
    assert load(sessions, Run, run_id).status == "halted"
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(Approval).where(Approval.run_id == run_id)) == 2
