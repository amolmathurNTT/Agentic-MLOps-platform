"""What the Discovery agent can do itself. Looking at the source (profile, sample, ...) is offered by the connector."""
from typing import Any

from pydantic import BaseModel

from backend.agents.base import Bench, Command


class Report(BaseModel):
    report: dict[str, Any]


class Validate(Command):
    name = "validate"
    about = ("Check the saved copy: empty values, single values, repeated ids, columns that give the outcome away. "
             "Also says which columns the platform will not use.")
    returns = Report

    def run(self, bench: Bench) -> Report:
        return Report(report=bench.lab.validate(bench.run_id))


COMMANDS = (Validate,)
