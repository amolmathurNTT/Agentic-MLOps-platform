"""PostgreSQL data source. Every session is read-only, whatever the login is allowed to do."""
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

import psycopg
from psycopg import sql
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from ..base import (Check, Column, ColumnProfile, CommonValue, ConnectorError, DataSource, ProbeResult, Sample, Table,
                    TableList, TableProfile, TableSchema)
from ..registry import register

MIN_GROUP = 10            # a value is shown in a profile only if at least this many rows share it
MIN_ROWS_FOR_RANGE = 100  # percentiles of very small tables would reveal single records
MAX_COMMON_VALUES = 20
MAX_TEXT = 200
NUMBERS = ("smallint", "integer", "bigint", "real", "double precision", "numeric")
DATES = ("date", "timestamp")


class PostgresConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str
    port: int = 5432
    database: str
    schema_name: str = Field(default="public", alias="schema")
    user: str
    password: SecretStr
    sslmode: Literal["disable", "prefer", "require", "verify-ca", "verify-full"] = "prefer"


@register
class PostgresDataSource(DataSource):
    impl = "postgres"
    Config = PostgresConfig
    config: PostgresConfig

    @contextmanager
    def _session(self):
        c = self.config
        try:
            with psycopg.connect(
                host=c.host, port=c.port, dbname=c.database, user=c.user, password=c.password.get_secret_value(),
                sslmode=c.sslmode, connect_timeout=10, application_name="agentic-mlops",
                options="-c statement_timeout=60s -c timezone=UTC -c datestyle=ISO",
            ) as db:
                db.read_only = True
                db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ  # one consistent view per call
                yield db
        except psycopg.errors.QueryCanceled as error:
            raise ConnectorError("The query took longer than 60 seconds and was stopped.") from error
        except psycopg.Error as error:
            raise ConnectorError(f"Postgres: {str(error).strip().splitlines()[0]}") from error

    # Discovery

    def probe(self) -> ProbeResult:
        try:
            with self._session() as db:
                checks = [Check(permission="connect", allowed=True)]
                if not db.execute("SELECT to_regnamespace(quote_ident(%s)) IS NOT NULL",
                                  [self.config.schema_name]).fetchone()[0]:
                    missing = f"schema '{self.config.schema_name}' does not exist"
                    return ProbeResult(checks=[*checks, Check(permission="list_tables", allowed=False, detail=missing)])
                tables = self._tables(db)
                readable = [t.name for t in tables if t.readable]
                blocked = [t.name for t in tables if not t.readable]
                checks.append(Check(permission="list_tables", allowed=bool(tables),
                                    detail=f"{len(tables)} tables" if tables else "the schema has no tables"))
                checks.append(Check(permission="read_columns", allowed=any(self._columns(db, t) for t in readable)))
                for table in readable:  # a real query, but it returns no rows
                    db.execute(sql.SQL("SELECT * FROM {} LIMIT 0").format(self._name(table)))
                checks.append(Check(permission="read_rows", allowed=bool(readable),
                                    detail=f"no access to: {', '.join(blocked)}" if blocked else ""))
                checks.append(self._check_read_only(db))
                return ProbeResult(checks=checks)
        except ConnectorError as error:
            return ProbeResult(checks=[Check(permission="connect", allowed=False, detail=str(error))])

    def _check_read_only(self, db) -> Check:
        """Advice, not a requirement: our own sessions are always read-only."""
        can_write = db.execute("""
            SELECT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user)
                OR has_schema_privilege(n.oid, 'CREATE')
                OR EXISTS (SELECT FROM pg_class c WHERE c.relnamespace = n.oid AND c.relkind IN ('r', 'p', 'v', 'f')
                           AND has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE'))
            FROM pg_namespace n WHERE n.nspname = %s""", [self.config.schema_name]).fetchone()[0]
        return Check(permission="read_only_login", allowed=not can_write,
                     detail="this login can change data. Use a read-only one" if can_write else "")

    def list_tables(self) -> TableList:
        with self._session() as db:
            return TableList(tables=self._tables(db))

    def get_schema(self, table: str) -> TableSchema:
        with self._session() as db:
            self._require(db, table)
            return TableSchema(table=table, columns=self._columns(db, table))

    def _tables(self, db) -> list[Table]:
        rows = db.execute("""
            SELECT c.relname, has_schema_privilege(n.oid, 'USAGE') AND has_table_privilege(c.oid, 'SELECT')
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f') AND NOT c.relispartition
            ORDER BY c.relname""", [self.config.schema_name])
        return [Table(name=name, readable=readable) for name, readable in rows]

    def _columns(self, db, table: str) -> list[Column]:
        rows = db.execute("""
            SELECT a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
                   EXISTS (SELECT FROM pg_index i WHERE i.indrelid = c.oid AND i.indisprimary AND a.attnum = ANY(i.indkey))
            FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped
            ORDER BY a.attnum""", [self.config.schema_name, table])
        return [Column(name=n, type=t, nullable=null, primary_key=key) for n, t, null, key in rows]

    def _require(self, db, table: str) -> None:
        found = {t.name: t.readable for t in self._tables(db)}
        if table not in found:
            raise ConnectorError(f"There is no table '{table}'.")
        if not found[table]:
            raise ConnectorError(f"This login may not read the table '{table}'.")

    def _name(self, table: str) -> sql.Identifier:
        return sql.Identifier(self.config.schema_name, table)

    # Data

    def profile(self, table: str) -> TableProfile:
        with self._session() as db:
            self._require(db, table)
            rows = db.execute(sql.SQL("SELECT count(*) FROM {}").format(self._name(table))).fetchone()[0]
            return TableProfile(table=table, rows=rows,
                                columns=[self._profile_column(db, table, c, rows) for c in self._columns(db, table)])

    def _profile_column(self, db, table: str, column: Column, rows: int) -> ColumnProfile:
        names = {"t": self._name(table), "c": sql.Identifier(column.name)}
        filled, distinct = db.execute(
            sql.SQL("SELECT count({c}), count(DISTINCT {c}::text) FROM {t}").format(**names)).fetchone()
        result = ColumnProfile(name=column.name, nulls=rows - filled, distinct=distinct)
        is_number = column.type.startswith(NUMBERS) and not column.type.endswith("[]")
        is_date = column.type.startswith(DATES) and not column.type.endswith("[]")
        if (is_number or is_date) and filled >= MIN_ROWS_FOR_RANGE:
            mean = sql.SQL("avg({c})::float8" if is_number else "NULL").format(**names)
            result.mean, result.p05, result.median, result.p95 = db.execute(sql.SQL("""
                SELECT {mean}, percentile_disc(0.05) WITHIN GROUP (ORDER BY {c})::text,
                       percentile_disc(0.5) WITHIN GROUP (ORDER BY {c})::text,
                       percentile_disc(0.95) WITHIN GROUP (ORDER BY {c})::text FROM {t}""").format(mean=mean, **names)
            ).fetchone()
        if distinct <= MAX_COMMON_VALUES:
            result.common_values = [CommonValue(value=v, count=n) for v, n in db.execute(sql.SQL("""
                SELECT left({c}::text, {length}), count(*) FROM {t} WHERE {c} IS NOT NULL
                GROUP BY {c}::text HAVING count(*) >= {least} ORDER BY 2 DESC, 1""").format(
                    length=sql.Literal(MAX_TEXT), least=sql.Literal(MIN_GROUP), **names))]
        return result

    def _sample(self, table: str, n: int) -> Sample:
        with self._session() as db:
            self._require(db, table)
            query = sql.SQL("SELECT to_jsonb(t) FROM (SELECT * FROM {} ORDER BY random() LIMIT {}) t")
            rows = [row for row, in db.execute(query.format(self._name(table), sql.Literal(n)))]
        return Sample(table=table, rows=[
            {k: v[:MAX_TEXT] if isinstance(v, str) else v for k, v in row.items()} for row in rows])

    def export(self, table: str, path: Path) -> int:
        with self._session() as db:
            self._require(db, table)
            keys = [sql.Identifier("t", c.name) for c in self._columns(db, table) if c.primary_key]
            order = sql.SQL(", ").join(keys) if keys else sql.SQL('t::text COLLATE "C"')
            query = sql.SQL("COPY (SELECT * FROM {} t ORDER BY {}) TO STDOUT (FORMAT csv, HEADER)")
            with db.cursor() as cursor, path.open("wb") as file:
                with cursor.copy(query.format(self._name(table), order)) as copy:
                    for chunk in copy:
                        file.write(chunk)
                return cursor.rowcount
