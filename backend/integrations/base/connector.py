"""What every connector has in common, whatever its category."""
from abc import ABC, abstractmethod
from typing import Any, ClassVar, Literal, NamedTuple

from pydantic import BaseModel, ValidationError

Tier = Literal["T0", "T1", "T2", "T3", "T4"]


class ConnectorError(Exception):
    """The connector could not do what was asked. The message is safe to show to users and agents."""


class SamplingNotApproved(ConnectorError):
    """Real rows were requested before the user approved it."""


class Check(BaseModel):
    permission: str
    allowed: bool
    detail: str = ""


class ProbeResult(BaseModel):
    checks: list[Check]

    def allows(self, permissions: tuple[str, ...]) -> bool:
        return set(permissions) <= {check.permission for check in self.checks if check.allowed}


class ToolSpec(BaseModel):
    """A tool agents can call, in the MCP tool format plus our permission tier (LLD section 9.1)."""
    name: str
    description: str
    inputSchema: dict
    outputSchema: dict
    tier: Tier


class Tool(NamedTuple):
    """Declares that the connector method of the same name is offered to agents."""
    description: str
    takes: type[BaseModel]
    returns: type[BaseModel]
    tier: Tier = "T0"


def run_tool(tools: dict[str, Tool], owner: object, name: str, args: dict[str, Any]) -> BaseModel:
    """Run a declared tool, which is the method of the same name, with arguments written by an LLM."""
    if name not in tools:
        raise ConnectorError(f"There is no tool '{name}'.")
    try:
        checked = tools[name].takes.model_validate(args)
    except ValidationError as error:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())
        raise ConnectorError(f"Wrong arguments for {name}. {problems}") from error
    return getattr(owner, name)(**dict(checked))


class Connector(ABC):
    category: ClassVar[str]
    impl: ClassVar[str]
    Config: ClassVar[type[BaseModel]]  # settings the user fills in, stored in Secrets Manager
    required_permissions: ClassVar[tuple[str, ...]]
    tools: ClassVar[dict[str, Tool]] = {}

    @abstractmethod
    def probe(self) -> ProbeResult:
        """Try each permission and report it. Never raises for a bad login or an unreachable server."""

    @classmethod
    def describe(cls) -> list[ToolSpec]:
        """Tools offered to agents."""
        return [ToolSpec(name=name, description=t.description, tier=t.tier, inputSchema=t.takes.model_json_schema(),
                         outputSchema=t.returns.model_json_schema()) for name, t in cls.tools.items()]

    def call(self, name: str, args: dict[str, Any]) -> BaseModel:
        return run_tool(self.tools, self, name, args)
