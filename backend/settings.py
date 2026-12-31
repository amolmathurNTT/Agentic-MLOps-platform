"""Platform settings, read from .env. LLM settings are separate, in configs/llm.yaml."""
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    postgres_password: SecretStr
    source_ro_password: SecretStr
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    platform_db: str = "platform"
    source_db: str = "source"

    aws_mode: Literal["emulator", "aws"] = "emulator"  # never affects Bedrock
    platform_aws_profile: str | None = None            # only used when aws_mode is "aws"
    emulator_endpoint: str = "https://127.0.0.1:9297"
    emulator_state: Path = ROOT / ".local-state" / "aws-emulator" / "9297"
    mirror_dir: Path = ROOT / ".local-state" / "s3"
    llm_config: Path = ROOT / "configs" / "llm.yaml"
    agent_service_url: str = "http://127.0.0.1:8080"
    prediction_api_url: str = "http://127.0.0.1:8090"
    api_url: str = "http://127.0.0.1:8000"             # the platform API, which also serves the UI
    ui_dev_url: str = "http://localhost:5173"          # Vite, while working on the UI
    ui_dir: Path = ROOT / "frontend" / "dist"
    mlflow_url: str = "http://127.0.0.1:5000"
    mlflow_bucket: str = "mlops-mlflow"                # where the MLflow server stores its files
    container_command: str = "podman --connection agentic-mlops"
    sandbox_image: str = "localhost/agentic-mlops-mlflow:3.19.0"  # has scikit-learn, and saves a second large image
    models_dir: Path = ROOT / ".local-state" / "models"
    heartbeat_seconds: float = 15
    stale_seconds: float = 120                         # no sign of life for this long means it has stopped
    retry_delay_seconds: int = 10                      # before a job that failed in the worker is tried again
    resource_prefix: str = ""                          # tests use it to stay apart from real data

    def db_url(self, database: str) -> URL:
        return URL.create("postgresql+psycopg", "postgres", self.postgres_password.get_secret_value(),
                          self.postgres_host, self.postgres_port, database)

    def name(self, resource: str) -> str:
        """Name of a queue, topic or secret."""
        return f"{self.resource_prefix}{resource}"

    def bucket(self, kind: Literal["datasets", "mlflow", "reports"]) -> str:
        return self.name(f"mlops-{kind}")

    def require_emulator(self, action: str) -> None:
        if self.aws_mode != "emulator":
            raise RuntimeError(f"{action} only runs against AWS Emulator, but aws_mode is '{self.aws_mode}'.")


@lru_cache
def get_settings() -> Settings:
    return Settings()
