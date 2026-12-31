"""The agent service in its own container, for tests. Uses the settings of the test, and is removed afterwards."""
import subprocess
from contextlib import contextmanager
from uuid import uuid4

import yaml
from running import ping, wait_until

from backend.sandbox import SandboxError
from backend.sandbox.local_container import LOCKED_DOWN, container, mount
from backend.settings import ROOT, get_settings

IMAGE = "localhost/agentic-mlops-agent-service:local"
NETWORK = "agentic-mlops_default"  # of infra/compose.yml


def build():
    """Quick if nothing has changed. Otherwise the tests could pass with yesterday's code."""
    container(get_settings(), "build", "-q", "-t", IMAGE, "-f", str(ROOT / "infra/agent-service/Dockerfile"), str(ROOT), seconds=900)


def logs(settings, name):
    done = subprocess.run([*settings.container_command.split(), "logs", name], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    return (done.stdout + done.stderr)[-3000:]


@contextmanager
def agent_container(settings, folder, script=None):
    """Sets `settings.agent_service_url`. `script`: replies of the fake LLM. Without it, the demo's."""
    name, llm = f"{settings.resource_prefix}agent-service-{uuid4().hex[:6]}", folder / f"llm-{uuid4().hex[:6]}"
    llm.mkdir()
    if script is not None:
        (llm / "script.yaml").write_text(yaml.safe_dump(script), encoding="utf-8")
    replies = "/llm/script.yaml" if script is not None else "configs/fake_llm/churn.yaml"
    (llm / "llm.yaml").write_text(yaml.safe_dump({"provider": "fake", "fake": {"script": replies}}), encoding="utf-8")
    env = {"POSTGRES_PASSWORD": settings.postgres_password.get_secret_value(), "SOURCE_RO_PASSWORD": "not-needed-here",
           "PLATFORM_DB": settings.platform_db, "RESOURCE_PREFIX": settings.resource_prefix, "LLM_CONFIG": "/llm/llm.yaml",
           "EMULATOR_STATE": "/emulator/9297", "FORWARD": "9297=aws-emulator:9297,5432=postgres:5432",
           "HEARTBEAT_SECONDS": str(settings.heartbeat_seconds), "STALE_SECONDS": str(settings.stale_seconds)}
    (llm / "env").write_text("".join(f"{k}={v}\n" for k, v in env.items()), encoding="utf-8")  # so that no password is in a command
    container(settings, "run", "-d", "--init", "--name", name, "--network", NETWORK, "--userns", "keep-id:uid=1000,gid=1000",
              *LOCKED_DOWN, "--tmpfs", "/tmp", "--env-file", str(llm / "env"), "-p", "127.0.0.1::8080",
              *mount(settings.emulator_state.parent, "/emulator"), *mount(llm, "/llm"),
              *mount(ROOT / "infra/agent-service/local.py", "/local.py"), IMAGE, "python", "/local.py")
    try:
        try:
            port = wait_until(lambda: container(settings, "port", name, "8080"), 10).splitlines()[0].rsplit(":", 1)[1]
            settings.agent_service_url = f"http://127.0.0.1:{port}"
            wait_until(lambda: ping(settings), 90)
        except (AssertionError, SandboxError) as error:
            raise AssertionError(logs(settings, name)) from error
        yield name
    finally:
        container(settings, "rm", "-f", "--ignore", "--time", "3", name)
