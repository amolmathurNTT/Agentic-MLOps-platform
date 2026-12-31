"""The supervisor can ask the user. The platform asks, see GuardedTools in backend/tools/client.py."""
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from backend.integrations.base import ToolSpec


class AskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    questions: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]] = Field(
        min_length=1, max_length=3)


ASK_USER = ToolSpec(
    name="ask_user", tier="T0", inputSchema=AskInput.model_json_schema(), outputSchema={"type": "object"},
    description="Ask the user up to three short questions at once. Work stops until they answer.")
