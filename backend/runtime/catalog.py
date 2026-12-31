"""The stages a plan may contain. Written in code, so an LLM can choose and arrange stages but not change the rules."""
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Any, Literal, NamedTuple

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from backend.agents.supervisor.answers import PlanDraft

PLATFORM = "platform"


class PlanError(Exception):
    """The plan breaks a rule. The message tells the supervisor what to correct."""


class NoSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ValidateSettings(NoSettings):
    max_missing_share: float = Field(default=0.5, gt=0, le=1, description="Columns with more empty values are not used")


class SplitSettings(NoSettings):
    test_share: float = Field(default=0.2, ge=0.1, le=0.4, description="Share of rows kept for the final evaluation")


def _split_commas(value: Any) -> Any:
    return [part.strip() for part in value.split(",")] if isinstance(value, str) else value


class TrainSettings(NoSettings):
    algorithms: Annotated[list[Literal["linear", "random_forest", "gradient_boosting"]], BeforeValidator(_split_commas),
                          Field(min_length=1, max_length=3, description="Separated by commas")] = ["linear", "gradient_boosting"]
    max_trials: int = Field(default=20, ge=1, le=100, description="Combinations to try, for all algorithms together")


class MonitorSettings(NoSettings):
    check_every_hours: int = Field(default=24, ge=1, le=168, description="Time between drift checks")
    drift_share: float = Field(default=0.3, gt=0, lt=1, description="Share of drifted columns that raises an alarm")


class Stage(NamedTuple):
    purpose: str
    owner: str
    lifecycle: tuple[int, ...]       # numbers from section 4 of the HLD
    after: tuple[str, ...] = ()      # must come later than these, as far as they are in the plan
    mandatory: bool = True
    needs_approval: bool = False     # asks again when it is reached, whatever the plan says
    settings: type[NoSettings] = NoSettings


CATALOG = {
    "snapshot": Stage("Save a fixed copy of the table", PLATFORM, (1,)),
    "validate": Stage("Check the quality of the saved copy", "discovery", (2,), ("snapshot",), settings=ValidateSettings),
    "split": Stage("Set aside data for the final evaluation", PLATFORM, (3,), ("snapshot", "validate"), settings=SplitSettings),
    "features": Stage("Prepare and combine columns", "training", (4,), ("split",), mandatory=False),
    "train": Stage("Try algorithms and settings", "training", (5,), ("split", "features"), settings=TrainSettings),
    "evaluate": Stage("Compare with a simple baseline and with the model in use", "evaluation", (6,), ("train",)),
    "register": Stage("Store the best model with its version", PLATFORM, (7,), ("evaluate",)),
    "deploy": Stage("Make the model available for predictions", PLATFORM, (8, 9), ("register",), needs_approval=True),
    "monitor_setup": Stage("Watch the model for drift and errors", PLATFORM, (10, 11), ("deploy",), settings=MonitorSettings),
}


class PlannedStage(BaseModel):
    key: str
    purpose: str
    description: str
    owner: str
    lifecycle: list[int]
    depends_on: list[str]
    settings: dict[str, Any]
    needs_approval: bool


def for_supervisor() -> list[dict]:
    """The catalog as the supervisor sees it."""
    return [{"key": key, "purpose": s.purpose, "mandatory": s.mandatory, "must_come_after": list(s.after),
             "settings": s.settings.model_json_schema()["properties"] if s.settings.model_fields else {}}
            for key, s in CATALOG.items()]


def build(draft: PlanDraft) -> list[PlannedStage]:
    """Check a draft and complete it from the catalog. Returns the stages in the order they will run."""
    problems, stages = [], {}
    for stage in draft.stages:
        if stage.key in stages:
            problems.append(f"'{stage.key}' is in the plan twice.")
        stages[stage.key] = stage
    if unknown := [key for key in stages if key not in CATALOG]:
        raise PlanError(f"Unknown stages: {', '.join(unknown)}. Available: {', '.join(CATALOG)}.")
    if missing := [key for key, s in CATALOG.items() if s.mandatory and key not in stages]:
        problems.append(f"Mandatory stages are missing: {', '.join(missing)}.")
    for key, stage in stages.items():
        if stray := [d for d in stage.depends_on if d not in stages]:
            problems.append(f"'{key}' depends on stages that are not in the plan: {', '.join(stray)}.")
    if problems:
        raise PlanError(" ".join(problems))

    sorter = TopologicalSorter({key: stage.depends_on for key, stage in stages.items()})
    try:
        order = list(sorter.static_order())
    except CycleError as error:
        raise PlanError(f"The stages depend on each other in a circle: {' -> '.join(error.args[1])}.") from error
    earlier: dict[str, set[str]] = {}
    for key in order:  # everything that is certain to be finished before this stage
        earlier[key] = set(stages[key].depends_on).union(*(earlier[d] for d in stages[key].depends_on))
        for needed in CATALOG[key].after:
            if needed in stages and needed not in earlier[key]:
                problems.append(f"'{key}' must come after '{needed}'. Add it to depends_on.")
    planned = []
    for key in order:
        rules = CATALOG[key]
        try:
            settings = _settings(key, stages[key].settings)
        except PlanError as error:
            problems.append(str(error))
            continue
        planned.append(PlannedStage(
            key=key, purpose=rules.purpose, description=stages[key].description, owner=rules.owner,
            lifecycle=list(rules.lifecycle), depends_on=stages[key].depends_on, settings=settings,
            needs_approval=rules.needs_approval))
    if problems:
        raise PlanError(" ".join(problems))
    return planned


def _settings(key: str, given: list) -> dict[str, Any]:
    names = [setting.name for setting in given]
    if len(set(names)) < len(names):
        raise PlanError(f"'{key}' has the same setting twice.")
    try:
        return CATALOG[key].settings.model_validate({s.name: s.value for s in given}).model_dump(mode="json")
    except ValidationError as error:
        details = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())
        raise PlanError(f"Wrong settings for '{key}': {details}.") from error
