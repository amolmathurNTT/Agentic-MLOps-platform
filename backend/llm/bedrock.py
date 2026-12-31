"""Claude on Amazon Bedrock. Needs the optional packages: uv sync --extra bedrock"""
import logging

from langchain_core.language_models import BaseChatModel

from backend.aws.clients import AWS_ERRORS, bedrock_client

from .base import LLMConfigError, LLMError, LLMProvider, LLMSchemaFailed, Usage

log = logging.getLogger(__name__)

REQUIRED = ("aws_profile", "region", "model_id", "effort", "max_tokens", "input_price", "output_price")


LOGIN = "The AWS login for the language model is missing or has expired. Sign in to AWS again, then continue."
EXPLAINED = {
    "ExpiredTokenException": LOGIN, "ExpiredToken": LOGIN, "UnrecognizedClientException": LOGIN, "InvalidSignatureException": LOGIN,
    "NoCredentialsError": LOGIN, "PartialCredentialsError": LOGIN, "CredentialRetrievalError": LOGIN, "TokenRetrievalError": LOGIN,
    "SSOTokenLoadError": LOGIN, "UnauthorizedSSOTokenError": LOGIN, "ProfileNotFound": LOGIN,
    "AccessDeniedException": "This AWS login may not use the language model. It needs the permission bedrock:InvokeModel for it.",
    "ResourceNotFoundException": "Amazon Bedrock does not offer this language model to the account in this region.",
    "ThrottlingException": "Amazon Bedrock is limiting the number of requests. Try again in a few minutes.",
    "ServiceQuotaExceededException": "The AWS account has reached its limit for this language model.",
}


def explain(error: Exception) -> LLMError:
    """Says what the user can do. The full text can name the account, so it only goes to the log."""
    details = getattr(error, "response", {}).get("Error", {})
    code, text = details.get("Code") or type(error).__name__, details.get("Message", "")
    log.warning("Bedrock call failed: %s", error)
    if "schema_enforcement" in text:
        return LLMSchemaFailed("the answer did not fit the required format")
    if "data retention" in text:
        return LLMError("This model needs the data retention mode 'aws_review' in the AWS account and region. See infra/README.md.")
    if code == "ValidationException":
        return LLMError(f"Amazon Bedrock rejected the request: {text[:300]}")
    return LLMError(EXPLAINED.get(code, f"Amazon Bedrock could not answer ({code}). Try again later."))


class Explained:
    """The Bedrock client, with errors that a user understands."""
    def __init__(self, client):
        self._client = client

    def __getattr__(self, name):
        return getattr(self._client, name)

    def converse(self, **request):
        try:
            return self._client.converse(**request)
        except AWS_ERRORS as error:
            raise explain(error) from error


class BedrockProvider(LLMProvider):
    def __init__(self, settings: dict, client=None):
        missing = [name for name in REQUIRED if settings.get(name) is None]
        if missing:
            raise LLMConfigError(f"set these under 'bedrock' in configs/llm.yaml: {', '.join(missing)}")
        self._settings = settings
        try:
            self._client = Explained(client or bedrock_client(settings["aws_profile"], settings["region"]))
        except AWS_ERRORS as error:
            raise explain(error) from error

    def chat_model(self, task: str) -> BaseChatModel:
        from langchain_aws import ChatBedrockConverse

        # Opus 5.6 rejects temperature, top_p and top_k, so none are set. Effort controls depth.
        return ChatBedrockConverse(
            client=self._client,
            model=self._settings["model_id"],
            region_name=self._settings["region"],
            max_tokens=self._settings["max_tokens"],
            reasoning_effort=self._settings["effort"],
        )

    def cost(self, usage: Usage) -> float:
        return (usage.input_tokens * self._settings["input_price"]
                + usage.output_tokens * self._settings["output_price"]) / 1_000_000
