"""Interface for running a model so that it can answer."""
from abc import ABC, abstractmethod
from pathlib import Path
from uuid import UUID


class ModelServer(ABC):
    @abstractmethod
    def ensure(self, version_id: UUID, folder: Path) -> str:
        """Start the server for this version if it is not running yet, wait until it answers, and return its address."""

    @abstractmethod
    def stop(self, version_id: UUID) -> None:
        """Safe to call if it is not running."""
