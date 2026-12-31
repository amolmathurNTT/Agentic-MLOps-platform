"""Runs our data programs and the agents' code away from everything else: no network, no logins, no access to files."""
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from backend.integrations.base import ConnectorError


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seconds: int = Field(default=600, gt=0)
    memory_mb: int = Field(default=4000, ge=1000)  # for each process
    cpus: int = Field(default=2, gt=0)
    output_mb: int = Field(default=200, gt=0)


class SandboxError(ConnectorError):
    """The program did not succeed. The message holds no data values, so agents and users may see it."""


class SandboxCrash(SandboxError):
    """Unexpected error. `log` may hold real rows: show it only if the user approved sampling."""

    def __init__(self, message: str, log: str = ""):
        super().__init__(message)
        self.log = log


class SandboxResult(NamedTuple):
    result: Any
    folder: Path  # the files that the program wrote
    log: str      # what it printed. May hold real rows


class Sandbox(ABC):
    @abstractmethod
    def run(self, program: str, job: dict, inputs: dict[str, Path], output: Path) -> SandboxResult:
        """Run a program from `programs/` with a job description and input files, and put what it writes in `output`."""
