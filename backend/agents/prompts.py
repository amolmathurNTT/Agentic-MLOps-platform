"""Prompts: Markdown files with a short header, in <agent>/prompts/<stage>.md.

After changing one, raise its `version` and run: python -m backend.agents.prompts
That notes the new version in prompts.lock.yaml. A unit test fails if it was forgotten, because every task records which
version it used, and one version must never stand for two texts.
"""
import hashlib
from pathlib import Path
from typing import NamedTuple

import yaml
from pydantic import BaseModel, ConfigDict, Field

HOME = Path(__file__).parent
LOCK = HOME / "prompts.lock.yaml"
TOOL_DATA = HOME / "shared" / "tool_data.md"


class Header(BaseModel):
    """For people and for the records. The model never sees it."""
    model_config = ConfigDict(extra="forbid")
    name: str
    version: int = Field(ge=1)
    description: str = Field(min_length=1)


class Prompt(NamedTuple):
    header: Header
    text: str  # what the model gets

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()[:12]

    @property
    def reference(self) -> str:
        """Kept with each task, for example "supervisor.plan@1 (3fa9c1d2b4e6)"."""
        return f"{self.header.name}@{self.header.version} ({self.digest})"


def load(agent: str, stage: str, uses_tools: bool) -> Prompt:
    """The safety rule about tool results is added here, so that no agent with tools can be without it."""
    path = HOME / agent / "prompts" / f"{stage}.md"
    start, header, text = path.read_text(encoding="utf-8").split("---\n", 2)
    if start:
        raise ValueError(f"{path} must start with a header between two lines of ---")
    rules = f"\n\n{TOOL_DATA.read_text(encoding='utf-8').strip()}" if uses_tools else ""
    return Prompt(Header.model_validate(yaml.safe_load(header)), text.strip() + rules)


def problems(prompts: list[Prompt], lock: dict[str, dict[int, str]]) -> list[str]:
    """Prompts whose text does not match what was noted for their version."""
    found = []
    for prompt in prompts:
        name, version = prompt.header.name, prompt.header.version
        known = lock.get(name, {})
        if version in known and known[version] != prompt.digest:
            found.append(f"{name}: the text has changed, but it is still version {version}. Raise the version.")
        elif version not in known and version <= max(known, default=0):
            found.append(f"{name}: version {version} is older than the latest one, {max(known)}.")
        elif version not in known:
            found.append(f"{name}: version {version} is new. Run: python -m backend.agents.prompts")
    return found


def read_lock() -> dict[str, dict[int, str]]:
    return yaml.safe_load(LOCK.read_text(encoding="utf-8")) if LOCK.exists() else {}


def note(prompts: list[Prompt], lock: dict[str, dict[int, str]]) -> tuple[dict[str, dict[int, str]], list[str]]:
    """The lock with all new versions, and what cannot be noted. Earlier versions are never changed."""
    refused = [p for p in problems(prompts, lock) if "is new" not in p]
    if refused:
        return lock, refused
    return {p.header.name: {**lock.get(p.header.name, {}), p.header.version: p.digest} for p in prompts}, []


if __name__ == "__main__":
    from .registry import JOBS
    noted, refused = note([job.prompt for job in JOBS.values()], read_lock())
    if refused:
        raise SystemExit("\n".join(refused))
    LOCK.write_text("# Written by python -m backend.agents.prompts. Do not edit.\n" + yaml.safe_dump(noted), encoding="utf-8", newline="\n")
    print("\n".join(job.prompt.reference for job in JOBS.values()))
