"""All agents. A new one needs a folder, a line here, its tools in configs/policy.yaml and its stages in runtime/catalog.py."""
from typing import Any

from pydantic import ValidationError

from backend.integrations.base import ConnectorError, ToolSpec

from .base import Command, Job
from .discovery.agent import JOBS as DISCOVERY
from .discovery.tools import COMMANDS as DISCOVERY_TOOLS
from .evaluation.agent import JOBS as EVALUATION
from .supervisor.agent import JOBS as SUPERVISOR
from .training.agent import JOBS as TRAINING
from .training.tools import COMMANDS as TRAINING_TOOLS

JOBS: dict[str, Job] = {job.stage: job for job in (*SUPERVISOR, *DISCOVERY, *TRAINING, *EVALUATION)}  # per stage of a run
COMMANDS: dict[str, type[Command]] = {command.name: command for command in (*DISCOVERY_TOOLS, *TRAINING_TOOLS)}


def describe() -> list[ToolSpec]:
    return [ToolSpec(name=c.name, description=c.about, tier=c.tier, inputSchema=c.model_json_schema(),
                     outputSchema=c.returns.model_json_schema()) for c in COMMANDS.values()]


def make(name: str, args: dict[str, Any]) -> Command:
    """A command from arguments written by an LLM."""
    if name not in COMMANDS:
        raise ConnectorError(f"There is no tool '{name}'.")
    try:
        return COMMANDS[name].model_validate(args)
    except ValidationError as error:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())
        raise ConnectorError(f"Wrong arguments for {name}. {problems}") from error
