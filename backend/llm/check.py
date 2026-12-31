"""Checks the real language model step by step, before a run depends on it. Costs a few cents.

python -m backend.llm.check          asks before it spends money
python -m backend.llm.check --yes    does not ask
"""
import sys

import yaml
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from backend.agents.discovery.answers import DataFindings
from backend.aws.clients import AWS_ERRORS, bedrock_account
from backend.settings import get_settings

from .base import LLMConfigError, LLMError, LLMProvider, Usage, check_stop_reason
from .bedrock import BedrockProvider, explain

PROFILE = {"name": "profile", "description": "Counts rows, and the empty values of each column.",
           "input_schema": {"type": "object", "properties": {"table": {"type": "string"}}, "required": ["table"]}}
DATA = """<tool_data>{"rows": 5000, "columns": [{"column": "plan", "empty": 0}, {"column": "churned", "empty": 0, "yes": 1250},
{"column": "cancel_date", "empty": 3750, "note": "empty for exactly the rows where churned is no"}]}</tool_data>"""


def converse(provider: LLMProvider) -> tuple[DataFindings, Usage]:
    """One small agent conversation: a tool call, its result, and a typed hand-over in the same conversation."""
    model, usage = provider.chat_model("check").bind_tools([PROFILE]), Usage()
    messages = [SystemMessage("You check data before a model is trained. Use the tool. Then name the columns that must not be used "
                              "for training because they are only known after the outcome."),
                HumanMessage("Table: customers. Column to predict: churned.")]
    for _ in range(3):
        reply = model.invoke(messages)
        usage += Usage.of(reply)
        check_stop_reason(reply)
        messages.append(reply)
        if not reply.tool_calls:
            break
        messages += [ToolMessage(DATA, tool_call_id=call["id"]) for call in reply.tool_calls]
    if not any(isinstance(m, ToolMessage) for m in messages):
        raise LLMError("the model did not use the tool")
    messages.append(HumanMessage("Now hand over your result in the required format."))
    result, more = provider.ask_typed("check.result", messages, DataFindings, [PROFILE])
    return result, usage + more


def main() -> int:
    config = yaml.safe_load(get_settings().llm_config.read_text(encoding="utf-8"))["bedrock"]
    try:
        provider = BedrockProvider(config)
        print("1. Settings are complete")
        try:
            account, retention = bedrock_account(config["aws_profile"], config["region"])
        except AWS_ERRORS as error:
            raise explain(error) from error
        print(f"2. The AWS login works. Account ending in {account[-4:]}, region {config['region']}")
        print(f"   Data retention: {retention or 'could not be read'}{'' if retention in ('aws_review', None) else '. The model may need aws_review'}")
        if "--yes" not in sys.argv and input(f"3. Send a small test to {config['model_id']}? It costs a few cents. [y/N] ").strip().lower() != "y":
            return 1
        result, usage = converse(provider)
    except (LLMError, LLMConfigError, RuntimeError) as error:
        print(f"Failed: {error}")
        return 1
    print(f"3. Tool call and typed hand-over work. {usage.input_tokens} tokens read, {usage.output_tokens} written, ${provider.cost(usage):.4f}")
    found = "cancel_date" in result.excluded_columns
    print(f"4. The model {'found' if found else 'did NOT find'} the column that gives the answer away. Left out: {', '.join(result.excluded_columns) or 'none'}")
    return 0 if found else 1


if __name__ == "__main__":
    sys.exit(main())
