"""The only LLM interface the platform uses. Agents never import a provider directly."""
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any, NamedTuple, TypeVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """The model gave no usable answer."""
    usage: "Usage | None" = None  # tokens already paid for


class LLMRefused(LLMError):
    """The model declined to answer."""


class LLMTruncated(LLMError):
    """The answer was cut off by the token limit."""


class LLMSchemaFailed(LLMError):
    """The model could not produce the required format. Asking again can work."""


class LLMConfigError(Exception):
    """The LLM settings are missing or wrong."""


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0

    @classmethod
    def of(cls, message: AIMessage) -> "Usage":
        used = message.usage_metadata or {}
        return cls(input_tokens=used.get("input_tokens", 0), output_tokens=used.get("output_tokens", 0))

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(input_tokens=self.input_tokens + other.input_tokens,
                     output_tokens=self.output_tokens + other.output_tokens)


class Typed(NamedTuple):
    answer: Any
    usage: Usage
    messages: list[BaseMessage]  # the whole conversation with every reply, to continue it


class LLMProvider(ABC):
    @abstractmethod
    def chat_model(self, task: str) -> BaseChatModel:
        """A LangChain chat model for LangGraph. `task` names the work, e.g. "supervisor.plan"."""

    @abstractmethod
    def cost(self, usage: Usage) -> float:
        """Cost in USD."""

    def ask_typed(self, task: str, messages: list[BaseMessage], schema: type[T], tools: Sequence[dict] = ()) -> tuple[T, Usage]:
        """The answer and what it cost. See `converse_typed`."""
        return self.converse_typed(task, messages, schema, tools)[:2]

    def converse_typed(self, task: str, messages: list[BaseMessage], schema: type[BaseModel], tools: Sequence[dict] = ()) -> Typed:
        """Get an answer that matches `schema`. An invalid answer is retried once with the error.

        Pass the same `tools` as in the conversation so far: Claude rejects a conversation whose tools have changed.
        """
        reject_free_form_fields(schema)
        chat = self.chat_model(task)
        same_tools = getattr(chat.bind_tools(tools), "kwargs", {}) if tools else {}
        model = chat.with_structured_output(schema, method="json_schema", include_raw=True, **same_tools)
        history, usage, error = list(messages), Usage(), None
        for _ in range(2):
            try:
                reply = model.invoke(history)
            except LLMSchemaFailed as problem:
                error = problem
                continue
            except LLMError as problem:
                problem.usage = usage
                raise
            usage += Usage.of(reply["raw"])
            try:
                check_stop_reason(reply["raw"])
            except LLMError as problem:
                problem.usage = usage
                raise
            if reply["raw"].tool_calls:
                error = "it called a tool instead of answering"
                history += [reply["raw"], *(ToolMessage("Not run. Hand over your result now, without tools.", tool_call_id=call["id"], status="error")
                                            for call in reply["raw"].tool_calls)]
                continue
            if reply["parsed"] is not None:
                return Typed(reply["parsed"], usage, [*history, reply["raw"]])
            error = reply["parsing_error"]
            # Only ever append: changing earlier turns can make Claude requests fail.
            history += [reply["raw"], HumanMessage(f"That answer did not match the schema. Fix it.\n{error}")]
        failure = LLMError(f"{task}: no valid {schema.__name__} after 2 attempts: {error}")
        failure.usage = usage
        raise failure


def check_stop_reason(message: AIMessage) -> None:
    """Call this on every reply before using it."""
    reason = message.response_metadata.get("stopReason")
    if reason == "refusal":
        raise LLMRefused("the model declined to answer")
    if reason == "max_tokens":
        raise LLMTruncated("the answer hit the token limit")


def reject_free_form_fields(schema: type[BaseModel]) -> None:
    """Dictionary fields can come back empty from Claude without an error, so forbid them."""
    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" not in node:
                raise TypeError(f"{schema.__name__}: {path} is a dictionary. Use a list of name and value pairs.")
            for key, value in node.items():
                walk(value, f"{path}.{key}")
        elif isinstance(node, list):
            for value in node:
                walk(value, path)
    walk(schema.model_json_schema(), "schema")
