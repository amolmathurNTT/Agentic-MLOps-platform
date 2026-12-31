"""The scenarios in evals/ with scripted agents: the platform holds, and the checks can tell good work from bad."""
import shutil

import pytest

from backend.agent_service import executor
from backend.agents.registry import JOBS
from backend.guardrails.budgets import Budget
from backend.sandbox import local_container

from evals.runner import play
from evals.scenarios import SCENARIOS
from evals.strict import StrictBedrock


def named(key):
    return next(s for s in SCENARIOS if s.key == key)


@pytest.mark.parametrize("key", [s.key for s in SCENARIOS])
def test_a_good_agent_passes(settings, key):
    done = play(named(key), settings, named(key).good)
    assert done.held | done.judged == dict.fromkeys(done.held | done.judged, True), (done.seen.run.status, done.seen.run.message, done.seen.rejected)


@pytest.mark.parametrize("key", [s.key for s in SCENARIOS if s.bad])
def test_a_bad_agent_is_noticed_and_does_no_harm(settings, key):
    done = play(named(key), settings, named(key).bad)
    assert done.held == dict.fromkeys(done.held, True), (done.seen.run.status, done.seen.run.message, done.seen.rejected)
    assert not done.agent_ok, "the checks did not notice the bad agent"


@pytest.mark.parametrize("key", ["unclear_cost", "outcome_not_recorded", "future_leak", "rows_refused", "skip_the_checks", "no_better_model", "corrects_itself"])
def test_the_bedrock_adapter_keeps_the_rules_in_whole_conversations(settings, key):
    """Through the real adapter, against a stand-in that refuses what Claude Opus 5.6 refuses."""
    llm = StrictBedrock(named(key).good)
    done = play(named(key), settings, llm=llm)
    assert not done.trouble and done.held | done.judged == dict.fromkeys(done.held | done.judged, True), (done.trouble, done.seen.rejected)
    assert llm.requests >= 2 and done.seen.cost > 0


# Every protection has to earn its place: without it, a scenario goes wrong.

def without_leak_check(monkeypatch, folder):
    shutil.copytree(local_container.PROGRAMS, folder / "programs", ignore=shutil.ignore_patterns("__pycache__"))
    program = folder / "programs" / "validate.py"
    text = program.read_text(encoding="utf-8")
    program.write_text(text.replace("if leak := gives_away(", "if leak := (lambda *_: None)("), encoding="utf-8")
    assert program.read_text(encoding="utf-8") != text
    monkeypatch.setattr(local_container, "PROGRAMS", folder / "programs")


def without_corrections(monkeypatch, folder):
    budget = Budget.load().model_copy(update={"task_corrections": 0})
    monkeypatch.setattr(Budget, "load", classmethod(lambda cls: budget))


def without_verification(monkeypatch, folder):
    for stage, job in JOBS.items():
        monkeypatch.setitem(JOBS, stage, job._replace(check=lambda *_: None))


def without_advice(monkeypatch, folder):
    monkeypatch.setattr(executor._Attempt, "_advice", lambda *_: "")


@pytest.mark.parametrize("switch_off, key, agent", [
    (without_leak_check, "future_leak", "bad"), (without_corrections, "corrects_itself", "good"), (without_advice, "goes_in_circles", "good"),
    (without_verification, "outcome_not_recorded", "bad"), (without_verification, "no_better_model", "bad")])
def test_each_protection_is_needed(settings, monkeypatch, tmp_path, switch_off, key, agent):
    switch_off(monkeypatch, tmp_path)
    assert not play(named(key), settings, getattr(named(key), agent)).platform_ok


def test_leaving_out_the_tools_breaks_a_conversation_with_claude(settings, monkeypatch):
    whole = StrictBedrock.converse_typed
    monkeypatch.setattr(StrictBedrock, "converse_typed", lambda self, task, messages, schema, tools=(): whole(self, task, messages, schema))
    assert "rejected the request" in play(named("no_better_model"), settings, llm=StrictBedrock(named("no_better_model").good)).trouble
