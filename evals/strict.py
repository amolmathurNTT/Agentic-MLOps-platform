"""A stand-in for Claude on Bedrock that answers from a script, but refuses what the real one refuses. No network, no cost.

It signs its thinking with the conversation before it. If that conversation is changed later, the signature no longer fits.
"""
import hashlib
import json
from types import SimpleNamespace

from botocore.exceptions import ClientError

from backend.llm.bedrock import BedrockProvider, Explained
from backend.llm.fake import FakeProvider

SETTINGS = {"aws_profile": "none", "region": "us-east-1", "model_id": "global.anthropic.claude-opus-5-6", "effort": "medium",
            "max_tokens": 16000, "input_price": 4.0, "output_price": 20.0}


class StrictBedrock(BedrockProvider):
    def __init__(self, script: dict):
        super().__init__(SETTINGS, client=object())
        self._script, self.requests = FakeProvider(script), 0

    def chat_model(self, task: str):
        self._client = Explained(_Client(self, task))
        return super().chat_model(task)


class _Client:
    def __init__(self, provider: StrictBedrock, task: str):
        self._provider, self._task = provider, task

    def converse(self, **request) -> dict:
        self._provider.requests += 1
        messages, tools = request["messages"], request.get("toolConfig", {})
        blocks = [block for message in messages for block in message["content"]]
        _need(tools or not any("toolUse" in b or "toolResult" in b for b in blocks), "toolConfig is missing")
        _need(not {"any", "tool"} & set(tools.get("toolChoice", {})), "tool_choice forces a tool")
        _need(not {"temperature", "topP"} & set(request["inferenceConfig"]), "sampling parameters are not supported")
        _need(messages[0]["role"] == "user" and all(a["role"] != b["role"] for a, b in zip(messages, messages[1:])), "roles must alternate")
        for position, message in enumerate(messages):
            for block in message["content"]:
                if "reasoningContent" in block:
                    _need(block["reasoningContent"]["reasoningText"]["signature"] == _sign(request, messages[:position]),
                          "thinking blocks do not belong to this conversation")
        asked = {b["toolUse"]["toolUseId"] for b in blocks if "toolUse" in b}
        _need(asked == {b["toolResult"]["toolUseId"] for b in blocks if "toolResult" in b}, "a tool call has no result")
        _need(self._task.endswith(".result") == ("outputConfig" in request), "the format does not fit the task")

        shown = json.dumps(messages, ensure_ascii=False).replace('\\"', '"')
        reply = self._provider._script.reply(self._task, [SimpleNamespace(content=shown)])
        content = [{"reasoningContent": {"reasoningText": {"text": "", "signature": _sign(request, messages)}}}]
        content += [{"text": reply.text}] if reply.text else []
        content += [{"toolUse": {"toolUseId": f"{c['id']}-{len(messages)}".replace(".", "-"), "name": c["name"], "input": c["args"]}}
                    for c in reply.tool_calls]
        return {"output": {"message": {"role": "assistant", "content": content}}, "metrics": {"latencyMs": 1}, "ResponseMetadata": {},
                "stopReason": "tool_use" if reply.tool_calls else "end_turn",
                "usage": {"inputTokens": 1000, "outputTokens": 100, "totalTokens": 1100}}


def _need(right: bool, message: str) -> None:
    if not right:
        raise ClientError({"Error": {"Code": "ValidationException", "Message": message}}, "Converse")


def _sign(request: dict, before: list) -> str:
    tools = request.get("toolConfig", {}).get("tools", [])
    return hashlib.sha256(json.dumps([request.get("system"), tools, before], sort_keys=True).encode()).hexdigest()
