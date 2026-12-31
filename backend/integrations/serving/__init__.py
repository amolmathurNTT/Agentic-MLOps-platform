"""Model servers as containers on this machine. They have no internet access and no logins."""
import time
from pathlib import Path
from uuid import UUID

import httpx

from backend.local_http import http
from backend.sandbox.local_container import LOCKED_DOWN, PROGRAMS, container, mount
from backend.settings import Settings

from ..base import ConnectorError
from ..base.serving import ModelServer

NETWORK = "mlops-serving"  # internal: reachable from this machine, but with no way out
START_SECONDS = 90


class LocalModelServer(ModelServer):
    def __init__(self, settings: Settings):
        self._settings = settings

    def name(self, version_id: UUID) -> str:
        return f"{self._settings.resource_prefix}model-{version_id}"

    def ensure(self, version_id: UUID, folder: Path) -> str:
        name = self.name(version_id)
        running = container(self._settings, "ps", "--filter", f"name=^{name}$", "--format", "{{.Names}}")
        if not running:
            container(self._settings, "network", "create", "--internal", "--ignore", NETWORK)
            container(self._settings, "run", "-d", "--replace", "--name", name, "--network", NETWORK, *LOCKED_DOWN,
                      "--tmpfs", "/tmp:size=100m", "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "OMP_NUM_THREADS=1",
                      *mount(PROGRAMS, "/programs"), *mount(folder, "/model"), "-p", "127.0.0.1::8000",
                      self._settings.sandbox_image, "python", "/programs/serve.py")
        port = container(self._settings, "port", name, "8000").splitlines()[0].rsplit(":", 1)[1]
        url, deadline = f"http://127.0.0.1:{port}", time.monotonic() + START_SECONDS
        while time.monotonic() < deadline:
            try:
                if http.get(f"{url}/health", timeout=5).status_code == 200:
                    return url
            except httpx.HTTPError:
                time.sleep(0.5)
        raise ConnectorError(f"The model server did not start within {START_SECONDS} seconds.")

    def stop(self, version_id: UUID) -> None:
        container(self._settings, "rm", "-f", "--ignore", "--time", "3", self.name(version_id))
