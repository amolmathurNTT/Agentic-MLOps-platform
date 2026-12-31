from pathlib import Path

import yaml

from .base import LLMConfigError, LLMProvider

ROOT = Path(__file__).resolve().parents[2]


def create_provider(config_path: str | Path = ROOT / "configs" / "llm.yaml") -> LLMProvider:
    """Build the provider named in the settings file."""
    config = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))
    name = config.get("provider")
    if name == "fake":
        from .fake import FakeProvider
        return FakeProvider.from_file(ROOT / config["fake"]["script"])
    if name == "bedrock":
        from .bedrock import BedrockProvider
        return BedrockProvider(config["bedrock"])
    raise LLMConfigError(f"unknown LLM provider '{name}'. Use 'fake' or 'bedrock'.")
