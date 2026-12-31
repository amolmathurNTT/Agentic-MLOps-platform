import hashlib
import json
from uuid import uuid4

import psycopg
import pytest
from data_source_contract import ODD, DataSourceContract
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.aws.bootstrap import bootstrap, mark_missing_secrets
from backend.aws.clients import platform_client
from backend.db.engine import platform_engine
from backend.db.models import Project
from backend.integrations import service
from backend.integrations.base import ConnectorError
from backend.integrations.postgres import PostgresDataSource
from backend.integrations.snapshot import take_snapshot
from demo.connect import connect_demo
from demo.seed import seed


@pytest.fixture(scope="session")
def config(settings):
    """A schema with the tables the contract expects. Returns the read-only login."""
    odd = psycopg.sql.Identifier("shop", ODD)
    with psycopg.connect(host=settings.postgres_host, port=settings.postgres_port, dbname=settings.source_db,
                         user="postgres", password=settings.postgres_password.get_secret_value()) as db:
        db.execute("CREATE SCHEMA shop")
        db.execute("CREATE TABLE shop.customers (id int PRIMARY KEY, plan text, usage float8, email text, joined date)")
        db.execute("""INSERT INTO shop.customers SELECT i,
            CASE WHEN i <= 200 THEN 'basic' WHEN i <= 295 THEN 'premium' ELSE 'trial' END,
            CASE WHEN i <= 30 THEN NULL WHEN i = 300 THEN 99999 ELSE i END,
            'user' || i || '@example.com', date '2026-01-01' + i % 300 FROM generate_series(1, 300) i""")
        db.execute("CREATE TABLE shop.salaries (amount int)")
        db.execute(psycopg.sql.SQL("CREATE TABLE {} (note text)").format(odd))
        db.execute(psycopg.sql.SQL("INSERT INTO {} VALUES ('private')").format(odd))
        db.execute("GRANT USAGE ON SCHEMA shop TO source_reader")
        db.execute(psycopg.sql.SQL("GRANT SELECT ON shop.customers, {} TO source_reader").format(odd))
    return {"host": settings.postgres_host, "port": settings.postgres_port, "database": settings.source_db,
            "schema": "shop", "user": "source_reader", "password": settings.source_ro_password.get_secret_value()}


def build(config, **changes):
    return PostgresDataSource(PostgresDataSource.Config.model_validate({**config, **changes}))


@pytest.fixture
def source(config):
    return build(config)


@pytest.fixture
def db(settings):
    engine = platform_engine(settings)
    with Session(engine) as session:
        yield session
        session.rollback()
    engine.dispose()


@pytest.fixture
def project(db):
    return db.scalar(select(Project.id))


class TestPostgres(DataSourceContract):
    pass


@pytest.mark.parametrize("change, permission, message", [
    ({"password": "wrong"}, "connect", "password authentication failed"),
    ({"port": 1}, "connect", "Postgres:"),
    ({"schema": "missing"}, "list_tables", "schema 'missing' does not exist"),
])
def test_probe_explains_what_is_wrong(config, change, permission, message):
    result = build(config, **change).probe()
    failed = next(c for c in result.checks if not c.allowed)
    assert failed.permission == permission and message in failed.detail
    assert not result.allows(PostgresDataSource.required_permissions)


def test_a_login_that_can_write_is_flagged_and_still_cannot_write(config, settings):
    admin = build(config, user="postgres", password=settings.postgres_password.get_secret_value())
    checks = {c.permission: c.allowed for c in admin.probe().checks}
    assert checks["read_only_login"] is False and checks["read_rows"] is True
    with pytest.raises(ConnectorError, match="read-only transaction"):
        with admin._session() as session:
            session.execute("DELETE FROM shop.customers")
    assert {c.permission: c.allowed for c in build(config).probe().checks}["read_only_login"] is True


def test_connect_stores_the_login_only_in_secrets_manager(settings, db, project, config):
    row = service.connect(settings, db, project, "postgres", config)
    db.flush()
    assert row.status == "connected"
    stored = str(db.execute(text("SELECT * FROM connector WHERE id = :id"), {"id": row.id}).one())
    assert config["password"] not in stored and config["password"] not in repr(service.open_connector(settings, row).config)
    secret = platform_client("secretsmanager", settings).get_secret_value(SecretId=row.config_ref)["SecretString"]
    assert json.loads(secret) == config


def test_failed_connector_cannot_be_opened_until_fixed(settings, db, project, config):
    row = service.connect(settings, db, project, "postgres", {**config, "password": "wrong"})
    assert row.status == "failed"
    with pytest.raises(ConnectorError, match="not ready"):
        service.open_connector(settings, row)
    assert service.reconnect(settings, db, row, config).status == "connected"
    assert service.open_connector(settings, row).list_tables().tables


def test_reconnecting_withdraws_sampling_approval(settings, db, project, config):
    row = service.connect(settings, db, project, "postgres", config)
    row.sampling_approved = True
    assert service.open_connector(settings, row).sample("customers").rows
    service.reconnect(settings, db, row, config)
    with pytest.raises(ConnectorError, match="approval"):
        service.open_connector(settings, row).sample("customers")


@pytest.mark.parametrize("how", [{"ForceDeleteWithoutRecovery": True}, {"RecoveryWindowInDays": 7}])
def test_lost_login_asks_for_a_reconnect(settings, db, project, config, how):
    row = service.connect(settings, db, project, "postgres", config)
    platform_client("secretsmanager", settings).delete_secret(SecretId=row.config_ref, **how)
    with pytest.raises(ConnectorError, match="Connect it again"):
        service.open_connector(settings, row)
    assert service.check(settings, row).status == "needs_reconnect"
    row.status = "connected"
    db.flush()
    assert mark_missing_secrets(settings, db) == 1  # what bootstrap does
    assert service.reconnect(settings, db, row, config).status == "connected"


def test_bad_settings_are_rejected_before_anything_is_saved(settings, db, project, config):
    with pytest.raises(ValueError):
        service.connect(settings, db, project, "postgres", {**config, "hots": "typo"})
    with pytest.raises(ValueError, match="unknown connector"):
        service.connect(settings, db, project, "oracle", config)


def test_snapshot_is_stored_checked_and_repeatable(settings, source):
    run, s3 = uuid4(), platform_client("s3", settings)
    first, second = (take_snapshot(settings, source, "customers", run) for _ in range(2))
    assert first == second and first.rows == 300
    bucket, key = first.uri.removeprefix("s3://").split("/", 1)
    body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    assert hashlib.sha256(body).hexdigest() == first.sha256
    schema_key = first.schema_uri.removeprefix(f"s3://{bucket}/")
    assert json.loads(s3.get_object(Bucket=bucket, Key=schema_key)["Body"].read())["columns"][0]["type"] == "integer"
    for lost in (key, schema_key):
        s3.delete_object(Bucket=bucket, Key=lost)
    assert bootstrap(settings)["files_restored"] == 2
    assert take_snapshot(settings, source, ODD, run).rows == 1


def test_demo_source_shows_the_planted_problems(settings, db):
    seed(settings)
    row = connect_demo(settings, db)
    db.flush()
    assert connect_demo(settings, db) is row and row.status == "connected"
    profile = service.open_connector(settings, row).profile("customers")
    columns = {c.name: c for c in profile.columns}
    churned = {v.value: v.count for v in columns["churned"].common_values}
    assert profile.rows == 5000 and columns["monthly_usage"].nulls == 278
    assert columns["cancel_date"].nulls == churned["0"]  # filled in only for customers who left
