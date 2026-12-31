"""Interface for the place that remembers experiments and model versions."""
from abc import ABC, abstractmethod
from pathlib import Path


class Tracking(ABC):
    @abstractmethod
    def log_trial(self, experiment: str, name: str, params: dict, metrics: dict[str, float], tags: dict[str, str],
                  files: list[Path]) -> str:
        """Save a finished trial with its files. Returns a reference to it."""

    @abstractmethod
    def add_file(self, ref: str, path: Path) -> None: ...

    @abstractmethod
    def download(self, ref: str, name: str, path: Path) -> Path: ...

    @abstractmethod
    def register(self, model: str, ref: str) -> int:
        """Returns the version number. Registering the same trial again returns the same number."""

    @abstractmethod
    def set_champion(self, model: str, version: int) -> None: ...
