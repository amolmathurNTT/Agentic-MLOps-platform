import pytest

from backend.integrations import registry
from backend.integrations.base import DataSource
from backend.integrations.postgres import PostgresDataSource


def test_catalog_describes_the_connect_form():
    entry = next(e for e in registry.catalog() if e.impl == "postgres")
    assert entry.category == "data_source" and "read_rows" in entry.required_permissions
    assert entry.config_schema["properties"]["password"]["writeOnly"] is True
    assert "schema" in entry.config_schema["properties"]


def test_incomplete_or_duplicate_connectors_are_rejected():
    class Half(DataSource):
        impl = "half"
    with pytest.raises(TypeError, match="export"):
        registry.register(Half)
    with pytest.raises(ValueError, match="already registered"):
        registry.register(PostgresDataSource)
