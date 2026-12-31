"""Installed connector implementations."""
from typing import TypeVar

from pydantic import BaseModel

from .base import Connector

C = TypeVar("C", bound=type[Connector])
_implementations: dict[str, type[Connector]] = {}


class CatalogEntry(BaseModel):
    category: str
    impl: str
    required_permissions: tuple[str, ...]
    config_schema: dict  # the UI builds the connect form from this


def register(implementation: C) -> C:
    """Class decorator that makes a connector available."""
    if implementation.__abstractmethods__:
        raise TypeError(f"{implementation.__name__} does not implement {sorted(implementation.__abstractmethods__)}")
    if implementation.impl in _implementations:
        raise ValueError(f"a connector named '{implementation.impl}' is already registered")
    _implementations[implementation.impl] = implementation
    return implementation


def get(impl: str) -> type[Connector]:
    if impl not in _implementations:
        raise ValueError(f"unknown connector '{impl}'. Installed: {', '.join(sorted(_implementations))}")
    return _implementations[impl]


def catalog() -> list[CatalogEntry]:
    return [CatalogEntry(category=c.category, impl=c.impl, required_permissions=c.required_permissions,
                         config_schema=c.Config.model_json_schema())
            for _, c in sorted(_implementations.items())]
