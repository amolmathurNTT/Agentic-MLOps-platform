"""How the worker hands a task to the agent service."""
import logging
from abc import ABC, abstractmethod
from uuid import UUID

import httpx

from backend.local_http import http

log = logging.getLogger(__name__)


class AgentRunner(ABC):
    @abstractmethod
    def start(self, task_id: UUID) -> None:
        """Ask for a task to be run. Never raises: a task that does not start is handed over again later."""


class LocalAgentRunner(AgentRunner):
    """Calls the agent service on this machine. AgentCore Runtime replaces it in v3."""

    def __init__(self, url: str):
        self._url = url

    def start(self, task_id: UUID) -> None:
        try:
            http.post(f"{self._url}/invocations", json={"task_id": str(task_id)}, timeout=10).raise_for_status()
        except httpx.HTTPError as error:
            log.warning("agent service did not take task %s: %s", task_id, error)
