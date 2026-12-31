"""What all agents are made of."""
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, ClassVar, Literal, NamedTuple
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend.integrations.base import ConnectorError, DataSource, Tier

from . import prompts

if TYPE_CHECKING:  # these use the agents' answer formats themselves
    from backend.runtime.lab import Lab
    from backend.runtime.records import Records


class Finding(BaseModel):
    kind: Literal["leak_risk", "missing_values", "class_imbalance", "data_quality", "other"]
    column: str | None = None
    detail: str


class StageSummary(BaseModel):
    """What an agent hands over. `blocked` means the work cannot continue on this data."""
    status: Literal["ok", "warn", "blocked"]
    findings: list[Finding]
    recommendations: list[str]
    open_questions: list[str]


class Bench(NamedTuple):
    """What a command works with."""
    lab: "Lab | Records"  # only the worker has a Lab, which can start containers. See Command.in_sandbox
    run_id: UUID
    show_output: bool = False  # printed text may hold real rows, so agents only see it if the user approved sampling


class Command(BaseModel):
    """A tool call as an object (Command pattern): its fields are the arguments, `run` does the work.

    So it can be saved by the agent service and carried out by the worker, see runtime/commands.py.
    """
    model_config = ConfigDict(extra="forbid")
    name: ClassVar[str]
    about: ClassVar[str]  # for the LLM
    returns: ClassVar[type[BaseModel]]
    tier: ClassVar[Tier] = "T0"
    in_sandbox: ClassVar[bool] = True  # False: only reads the run's records, so the agent service does it itself

    def run(self, bench: Bench) -> BaseModel:
        """Must be safe to repeat. Raises ConnectorError with a message that is safe to show to an agent."""
        raise NotImplementedError


class Facts(NamedTuple):
    """What an answer is checked against, because an LLM can name things that do not exist."""
    task_input: dict
    source: DataSource
    records: "Records"
    run_id: UUID
    do: Callable[..., dict]  # runs a command of this stage: do("validate")

    def must_have(self, columns: list[str], table: str) -> None:
        present = [column.name for column in self.source.get_schema(table).columns]
        missing = [column for column in columns if column not in present]
        if missing:
            raise ConnectorError(f"The table '{table}' has no column {', '.join(missing)}. It has: {', '.join(present)}.")


def _nothing_to_check(result: Any, facts: Facts) -> None:
    pass


class Job(NamedTuple):
    """One stage done by an agent. An agent can have several jobs, each with its own prompt."""
    stage: str  # its prompt is in <agent>/prompts/<stage>.md
    name: str   # for the LLM adapter, for example to choose a model per job. Starts with the agent's name
    result: type[BaseModel]
    tools: tuple[str, ...] = ()  # the most this stage may use. configs/policy.yaml can only take tools away
    # Raises ConnectorError or PlanError with a message that helps the agent correct itself.
    check: Callable[[Any, Facts], None] = _nothing_to_check
    hand_over: Callable[[Any], BaseModel] = lambda answer: answer  # what the next stages get to see

    @property
    def agent(self) -> str:
        return self.name.split(".")[0]

    @property
    def prompt(self) -> prompts.Prompt:
        return prompts.load(self.agent, self.stage, uses_tools=bool(self.tools))
