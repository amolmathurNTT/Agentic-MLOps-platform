import json

import pytest
from botocore.exceptions import ClientError, NoCredentialsError
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from pydantic import BaseModel

from backend.aws.clients import bedrock_client
from backend.llm import LLMConfigError, LLMError, LLMRefused, LLMTruncated, Usage, create_provider
from backend.llm.bedrock import BedrockProvider
from backend.llm.check import converse
from backend.llm.fake import FakeProvider
from backend.settings import ROOT

ASK = [HumanMessage("Which column is the target?")]
SETTINGS = {"aws_profile": "test", "region": "us-east-1", "model_id": "global.anthropic.claude-opus-5-6",
            "effort": "medium", "max_tokens": 16000, "input_price": 4.0, "output_price": 20.0}


class Goal(BaseModel):
    target: str
    minimum_rows: int


GOOD, BAD = {"target": "churned", "minimum_rows": 500}, {"target": "churned"}


class StubBedrock:
    """Stands in for the boto3 client and records what would be sent to AWS."""
    def __init__(self, *texts, stop_reason="end_turn"):
        self.texts, self.stop_reason, self.requests = list(texts), stop_reason, []

    def converse(self, **request):
        self.requests.append(request)
        return {"output": {"message": {"role": "assistant", "content": [{"text": self.texts.pop(0)}]}},
                "stopReason": self.stop_reason, "metrics": {"latencyMs": 1}, "ResponseMetadata": {},
                "usage": {"inputTokens": 100, "outputTokens": 10, "totalTokens": 110}}


def make(kind, *answers, stop_reason="end_turn"):
    if kind == "fake":
        return FakeProvider({"t": [{"data": a, "stop_reason": stop_reason} for a in answers]})
    return BedrockProvider(SETTINGS, client=StubBedrock(*map(json.dumps, answers), stop_reason=stop_reason))


both = pytest.mark.parametrize("kind", ["fake", "bedrock"])


# The same behaviour must hold for every provider.
@both
def test_typed_answer(kind):
    goal, usage = make(kind, GOOD).ask_typed("t", ASK, Goal)
    assert goal == Goal(**GOOD) and usage.output_tokens > 0


@both
def test_invalid_answer_is_retried_once(kind):
    goal, _ = make(kind, BAD, GOOD).ask_typed("t", ASK, Goal)
    assert goal.minimum_rows == 500


@both
def test_gives_up_after_two_invalid_answers(kind):
    with pytest.raises(LLMError, match="after 2 attempts"):
        make(kind, BAD, BAD, GOOD).ask_typed("t", ASK, Goal)


@both
@pytest.mark.parametrize("reason, error", [("refusal", LLMRefused), ("max_tokens", LLMTruncated)])
def test_refused_or_cut_off_answer_is_never_used(kind, reason, error):
    with pytest.raises(error):
        make(kind, GOOD, stop_reason=reason).ask_typed("t", ASK, Goal)


@both
def test_dictionary_fields_are_rejected(kind):
    class Loose(BaseModel):
        metrics: dict[str, float]
    with pytest.raises(TypeError, match="dictionary"):
        make(kind, {}).ask_typed("t", ASK, Loose)


def test_default_config_runs_an_agent_with_tools_in_langgraph():
    @tool
    def list_tables() -> list[str]:
        """List tables."""
        return ["customers"]

    @tool
    def get_schema(table: str) -> list[str]:
        """List the columns of a table."""
        return ["customer_id", "cancel_date", "churned"]

    @tool
    def profile(table: str) -> dict:
        """Describe a table."""
        return {"rows": 5000}

    provider, tools = create_provider(ROOT / "tests" / "llm.yaml"), [list_tables, get_schema, profile]
    assert isinstance(provider, FakeProvider)
    model = provider.chat_model("discovery").bind_tools(tools)
    graph = StateGraph(MessagesState)
    graph.add_node("agent", lambda state: {"messages": [model.invoke(state["messages"])]})
    graph.add_node("tools", ToolNode(tools))
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition)
    graph.add_edge("tools", "agent")
    messages = graph.compile().invoke({"messages": [HumanMessage("Inspect the data")]})["messages"]
    assert [m.name for m in messages if m.type == "tool"] == ["get_schema", "profile"]
    assert "cancel_date" in messages[-1].content


def test_fake_reports_a_missing_reply():
    with pytest.raises(LLMConfigError, match="no reply number 1 for task 'unknown'"):
        FakeProvider({}).chat_model("unknown").invoke(ASK)


def test_fake_rejects_what_opus_rejects():
    model = FakeProvider({}).chat_model("t")
    with pytest.raises(ValueError, match="forced tool"):
        model.bind_tools([], tool_choice="any")
    with pytest.raises(ValueError, match="json_schema"):
        model.with_structured_output(Goal)


def test_bedrock_request_follows_opus_rules():
    provider = make("bedrock", GOOD)
    provider.ask_typed("t", ASK, Goal)
    request = provider._client.requests[0]
    assert request["modelId"] == SETTINGS["model_id"]
    assert request["inferenceConfig"] == {"maxTokens": 16000}  # no temperature or top_p
    assert "toolConfig" not in request
    assert request["outputConfig"]["textFormat"]["type"] == "json_schema"
    assert request["additionalModelRequestFields"]["output_config"]["effort"] == "medium"


def test_agent_tools_reach_bedrock_in_the_right_format():
    from backend.agent_service.executor import as_llm_tools
    from backend.integrations.postgres import PostgresDataSource
    provider = BedrockProvider(SETTINGS, client=StubBedrock("done"))
    provider.chat_model("t").bind_tools(as_llm_tools(PostgresDataSource.describe())).invoke(ASK)
    config = provider._client.requests[0]["toolConfig"]
    sent = {t["toolSpec"]["name"]: t["toolSpec"]["inputSchema"]["json"] for t in config["tools"]}
    assert sent["profile"]["required"] == ["table"] and "sample" in sent and "toolChoice" not in config


THINKING = {"reasoningContent": {"reasoningText": {"text": "", "signature": "signed-by-claude"}}}
USE_TOOL = {"toolUse": {"toolUseId": "t1", "name": "profile", "input": {"table": "customers"}}}
FOUND = {"status": "ok", "findings": [], "recommendations": [], "open_questions": [], "excluded_columns": ["cancel_date"]}


class Replies(StubBedrock):
    """Answers with whole messages, or raises an error."""
    def converse(self, **request):
        self.requests.append(json.loads(json.dumps(request)))  # as it was at that moment
        content = self.texts.pop(0)
        if isinstance(content, Exception):
            raise content
        return {"output": {"message": {"role": "assistant", "content": content}}, "metrics": {"latencyMs": 1}, "ResponseMetadata": {},
                "stopReason": "tool_use" if any("toolUse" in block for block in content) else "end_turn",
                "usage": {"inputTokens": 100, "outputTokens": 10, "totalTokens": 110}}


def refused(code, message=""):
    return ClientError({"Error": {"Code": code, "Message": message}}, "Converse")


def test_a_conversation_is_only_ever_added_to():
    """Claude rejects its own earlier thinking if the system text, the tools or an earlier message have changed."""
    client = Replies([THINKING, USE_TOOL], [THINKING, {"text": "One leak."}], [THINKING, USE_TOOL], [{"text": json.dumps(FOUND)}])
    result, usage = converse(BedrockProvider(SETTINGS, client=client))
    assert result.excluded_columns == ["cancel_date"] and usage.output_tokens == 40
    assert len(client.requests) == 4  # the third reply called a tool instead of answering
    for before, after in zip(client.requests, client.requests[1:]):
        assert after["system"] == before["system"] and after["toolConfig"] == before["toolConfig"]
        assert after["messages"][:len(before["messages"])] == before["messages"]
    assert client.requests[1]["messages"][1]["content"] == [THINKING, USE_TOOL]
    assert client.requests[3]["messages"][-1]["content"][0]["toolResult"]["status"] == "error"


@pytest.mark.parametrize("error, message", [
    (refused("ExpiredTokenException"), "Sign in to AWS again"), (NoCredentialsError(), "Sign in to AWS again"),
    (refused("AccessDeniedException", "arn:aws:iam::123456789012:user/x is not authorized"), "bedrock:InvokeModel"),
    (refused("ValidationException", "data retention mode 'default' is not available for this model"), "aws_review"),
    (refused("ThrottlingException"), "few minutes"), (refused("Strange"), "Strange")])
def test_aws_errors_say_what_to_do(error, message):
    with pytest.raises(LLMError, match=message) as caught:
        BedrockProvider(SETTINGS, client=Replies(error)).ask_typed("t", ASK, Goal)
    assert "123456789012" not in str(caught.value)


def test_a_failed_format_is_asked_again():
    client = Replies(refused("ValidationException", "schema_enforcement_failed"), [{"text": json.dumps(GOOD)}])
    assert BedrockProvider(SETTINGS, client=client).ask_typed("t", ASK, Goal)[0] == Goal(**GOOD)
    assert client.requests[0] == client.requests[1]


def test_failed_answers_still_report_what_they_cost():
    with pytest.raises(LLMError) as caught:
        make("bedrock", BAD, BAD).ask_typed("t", ASK, Goal)
    assert caught.value.usage == Usage(input_tokens=200, output_tokens=20)


def test_bedrock_cost_and_required_settings():
    assert make("bedrock").cost(Usage(input_tokens=1_000_000, output_tokens=100_000)) == pytest.approx(6.0)
    with pytest.raises(LLMConfigError, match="aws_profile, input_price"):
        BedrockProvider({**SETTINGS, "aws_profile": None, "input_price": None})


@pytest.mark.parametrize("name, value", [("AWS_ENDPOINT_URL", "https://127.0.0.1:9297"),
                                         ("AWS_CA_BUNDLE", ".local-state/aws-emulator/9297/ca.pem")])
def test_bedrock_never_uses_the_emulator(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError, match=name):
        bedrock_client("test", "us-east-1")
