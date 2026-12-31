"""Interface for places that hold training data."""
from abc import abstractmethod
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from .connector import Connector, SamplingNotApproved, Tool

MAX_SAMPLE_ROWS = 20


class Table(BaseModel):
    name: str
    readable: bool


class TableList(BaseModel):
    tables: list[Table]


class Column(BaseModel):
    name: str
    type: str
    nullable: bool
    primary_key: bool


class TableSchema(BaseModel):
    table: str
    columns: list[Column]


class CommonValue(BaseModel):
    value: str
    count: int


class ColumnProfile(BaseModel):
    name: str
    nulls: int
    distinct: int
    mean: float | None = None
    p05: str | None = None
    median: str | None = None
    p95: str | None = None
    common_values: list[CommonValue] = []


class TableProfile(BaseModel):
    table: str
    rows: int
    columns: list[ColumnProfile]


class Sample(BaseModel):
    table: str
    rows: list[dict[str, Any]]


class NoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TableInput(NoInput):
    table: str = Field(description="A table name from list_tables")


class SampleInput(TableInput):
    n: int = Field(default=5, ge=1, le=MAX_SAMPLE_ROWS, description="Number of rows")


class DataSource(Connector):
    category = "data_source"
    required_permissions: ClassVar[tuple[str, ...]] = ("connect", "list_tables", "read_columns", "read_rows")
    tools = {
        "list_tables": Tool("List the tables, and whether each one can be read.", NoInput, TableList),
        "get_schema": Tool("List the columns of a table.", TableInput, TableSchema),
        "profile": Tool("Row count, missing values, distinct values and typical values for each column.",
                        TableInput, TableProfile),
        "sample": Tool("Read a few real rows. Needs the user's approval.", SampleInput, Sample, tier="T1"),
    }

    def __init__(self, config: BaseModel, sampling_approved: bool = False):
        self.config, self.sampling_approved = config, sampling_approved

    @abstractmethod
    def list_tables(self) -> TableList: ...

    @abstractmethod
    def get_schema(self, table: str) -> TableSchema: ...

    @abstractmethod
    def profile(self, table: str) -> TableProfile:
        """Statistics only. They reach the LLM without approval, so they must not reveal single records:
        no minimum or maximum, and no value shared by fewer than 10 rows."""

    @abstractmethod
    def export(self, table: str, path: Path) -> int:
        """Write the whole table to a CSV file and return its row count. For platform code, not for agents.
        Unchanged data must always give an identical file."""

    @abstractmethod
    def _sample(self, table: str, n: int) -> Sample: ...

    def sample(self, table: str, n: int = 5) -> Sample:
        """Real rows. Refused until the user approves it, even if a caller skips the policy engine."""
        if not self.sampling_approved:
            raise SamplingNotApproved("Reading sample rows from this connector needs the user's approval.")
        return self._sample(table, SampleInput(table=table, n=n).n)
