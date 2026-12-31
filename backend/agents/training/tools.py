"""What the Training agent can do. All of it works on the run's own copy of the data."""
from typing import Any

from pydantic import BaseModel, Field

from backend.agents.base import Bench, Command
from backend.sandbox import SandboxCrash

from .algorithms import ALGORITHMS

MAX_LOG = 4000


class CodeResult(BaseModel):
    worked: bool
    problem: str = ""
    result: dict[str, Any] = {}
    printed: str = ""


class RunCode(Command):
    name, tier = "run_code", "T2"
    about = "Try feature code on the training rows. The column to predict is not available."
    returns = CodeResult
    code: str = Field(min_length=1, max_length=20_000, description="Python that defines add_features(df) and returns a DataFrame")

    def run(self, bench: Bench) -> CodeResult:
        def printed(log: str) -> str:
            return log[-MAX_LOG:] if bench.show_output else "(hidden: the user has not approved reading real rows)" if log else ""
        try:
            done = bench.lab.try_features(bench.run_id, self.code)
        except SandboxCrash as error:
            return CodeResult(worked=False, problem=str(error), printed=printed(error.log))
        return CodeResult(worked=True, result=done.result, printed=printed(done.log))


class TrialResult(BaseModel):
    name: str
    params: dict[str, Any]
    scores: dict[str, Any]  # cross-validation on the training rows


class Trials(BaseModel):
    metric: str
    trials: list[TrialResult]
    trials_left: int


def _trials(bench: Bench, trials: list) -> Trials:
    facts = bench.lab.facts(bench.run_id)
    return Trials(metric=facts.goal.metric, trials_left=facts.settings["train"]["max_trials"] - len(bench.lab.trials(bench.run_id)),
                  trials=[TrialResult(name=t.name, params=t.params, scores=t.scores) for t in trials])


class Fit(Command):
    name, tier = "fit", "T2"
    about = "Train an algorithm with one or more settings and score each by cross-validation. Every setting is one trial."
    returns = Trials
    algorithm: str = Field(description="linear, random_forest or gradient_boosting, as far as the plan allows it")
    settings: list[dict[str, Any]] = Field(min_length=1, max_length=20, description="One entry per trial. Leave a value out to use its default. "
        + " ".join(f"{name}: {', '.join(model.model_fields)}." for name, model in ALGORITHMS.items()))

    def run(self, bench: Bench) -> Trials:
        return _trials(bench, bench.lab.fit(bench.run_id, self.algorithm, self.settings))


class Query(Command):  # the Evaluation agent uses it too
    name = "query"
    about = "List all trials of this run with their scores."
    returns = Trials
    in_sandbox = False

    def run(self, bench: Bench) -> Trials:
        return _trials(bench, bench.lab.trials(bench.run_id))


COMMANDS = (RunCode, Fit, Query)
