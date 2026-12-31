"""Scripted LLM: no network and no cost. It enforces the same limits as Claude Opus 5.6 on Bedrock."""
import json
import threading
import time
from pathlib import Path
from typing import Any

import yaml
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda

from .base import LLMConfigError, LLMProvider, Usage


class FakeProvider(LLMProvider):
    def __init__(self, script: dict[str, list[dict]]):
        self._script, self._next, self._lock = script, {}, threading.Lock()
        self.calls: list[tuple[str, list]] = []  # (task, messages), for assertions in tests

    @classmethod
    def from_file(cls, path: str | Path) -> "FakeProvider":
        return cls(yaml.safe_load(Path(path).read_text(encoding="utf-8")))

    def chat_model(self, task: str) -> BaseChatModel:
        return FakeChatModel(provider=self, task=task)

    def cost(self, usage: Usage) -> float:
        return 0.0

    def reply(self, task: str, messages: list) -> AIMessage:
        with self._lock:
            index = self._next.get(task, 0)
            replies = self._script.get(task, [])
            if index >= len(replies) and replies and not replies[-1].get("tool_calls"):
                index = len(replies) - 1  # a model that stays with its last answer
            if index >= len(replies):
                raise LLMConfigError(f"fake LLM: no reply number {index + 1} for task '{task}'. Add it to the script.")
            self._next[task] = index + 1
            self.calls.append((task, list(messages)))
        step = replies[index]
        if "cases" in step:  # the first one whose text appears in the conversation. The last one needs no text
            shown = "\n".join(str(m.content) for m in messages)
            step = next(case for case in step["cases"] if case.get("if_shown", "") in shown)
        time.sleep(step.get("delay", 0))
        text = json.dumps(step["data"]) if "data" in step else step.get("text", "")
        tool_calls = [{"name": c["name"], "args": c.get("args", {}), "id": f"{task}-{index}-{n}"}
                      for n, c in enumerate(step.get("tool_calls", []))]
        used = {"input_tokens": sum(len(str(m.content)) for m in messages) // 4, "output_tokens": len(text) // 4}
        return AIMessage(
            content=text, tool_calls=tool_calls,
            response_metadata={"stopReason": step.get("stop_reason", "tool_use" if tool_calls else "end_turn")},
            usage_metadata={**used, "total_tokens": sum(used.values())},
        )


class FakeChatModel(BaseChatModel):
    provider: Any
    task: str

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self.provider.reply(self.task, messages))])

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        if tool_choice not in (None, "auto", "none"):
            raise ValueError("Claude Opus 5.6 rejects forced tool calls. Use tool_choice='auto'.")
        return self

    def with_structured_output(self, schema, *, include_raw=False, method="function_calling", **kwargs):
        if method != "json_schema":
            raise ValueError("Claude Opus 5.6 needs method='json_schema' for typed answers.")
        parser = PydanticOutputParser(pydantic_object=schema)

        def run(messages):
            raw, parsed, error = self.invoke(messages), None, None
            try:
                parsed = parser.invoke(raw)
            except Exception as problem:
                if not include_raw:
                    raise
                error = problem
            return {"raw": raw, "parsed": parsed, "parsing_error": error} if include_raw else parsed

        return RunnableLambda(run)
