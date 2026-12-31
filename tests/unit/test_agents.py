"""Agents, their prompts and the policy must fit together."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

from backend import agents
from backend.agents import prompts
from backend.agents.registry import COMMANDS, DISCOVERY, EVALUATION, JOBS, SUPERVISOR, TRAINING
from backend.guardrails.policy import Policy
from backend.llm.fake import FakeProvider
from backend.runtime.catalog import CATALOG, PLATFORM
from backend.settings import ROOT


@pytest.mark.parametrize("stage", JOBS)
def test_each_job_has_a_prompt_and_only_allowed_tools(stage):
    job = JOBS[stage]
    assert set(job.tools) <= set(Policy.load().agents[job.agent])
    for tool in {"ask_user", *COMMANDS} - set(job.tools):
        assert not re.search(rf"`{tool}`", job.prompt.text), f"the prompt mentions {tool}, which this stage may not use"


def test_every_agent_folder_is_registered_and_complete():
    home = Path(agents.__file__).parent
    assert {f"{job.agent}/{job.stage}" for job in JOBS.values()} == {f"{f.parents[1].name}/{f.stem}" for f in home.glob("*/prompts/*")}
    assert {f.parent.name for f in home.glob("*/agent.py")} == {job.agent for job in JOBS.values()} == set(Policy.load().agents)


def test_every_prompt_is_noted_under_its_version():
    """If this fails after changing a prompt: raise its version, then run python -m backend.agents.prompts"""
    assert prompts.problems([job.prompt for job in JOBS.values()], prompts.read_lock()) == []
    assert [job.prompt.header.name for job in JOBS.values()] == [job.name for job in JOBS.values()]


def test_one_version_never_stands_for_two_texts():
    def prompt(version, text):
        return prompts.Prompt(prompts.Header(name="a", version=version, description="x"), text)
    lock, _ = prompts.note([prompt(1, "old")], {})
    assert "still version 1" in prompts.note([prompt(1, "new")], lock)[1][0]
    second, refused = prompts.note([prompt(2, "new")], lock)
    assert refused == [] and second["a"] == {**lock["a"], 2: prompt(2, "new").digest}
    assert "older than the latest" in prompts.problems([prompt(1, "x")], {"a": {2: "y"}})[0]


def test_the_model_gets_the_safety_rule_but_never_the_header():
    rule = prompts.TOOL_DATA.read_text(encoding="utf-8").strip()
    for job in JOBS.values():
        assert job.prompt.text.count(rule) == bool(job.tools), job.name
        assert job.prompt.header.description not in job.prompt.text and "version:" not in job.prompt.text and "---" not in job.prompt.text


def test_two_jobs_never_share_a_stage_or_a_name():
    declared = [job for agent in (DISCOVERY, EVALUATION, SUPERVISOR, TRAINING) for job in agent]
    assert len(JOBS) == len({job.name for job in declared}) == len(declared)


def test_the_agent_service_does_not_even_load_what_starts_containers():
    forbidden = ("backend.runtime.lab", "backend.runtime.graph", "backend.sandbox.local_container", "backend.integrations.serving")
    code = f"import sys, backend.agent_service.app; print([m for m in {forbidden} if m in sys.modules])"
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert done.stdout.strip() == "[]", done.stdout + done.stderr


def test_agent_stages_of_the_catalog_belong_to_the_agent_that_does_them():
    for key, stage in CATALOG.items():
        assert stage.owner == (JOBS[key].agent if key in JOBS else PLATFORM)


def test_a_scripted_reply_can_depend_on_what_was_shown():
    from langchain_core.messages import HumanMessage
    script = {"t": [{"cases": [{"if_shown": "good", "text": "yes"}, {"text": "no"}]}]}
    assert [FakeProvider(script).reply("t", [HumanMessage(m)]).text for m in ("all good", "bad")] == ["yes", "no"]
