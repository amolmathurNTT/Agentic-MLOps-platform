from contextlib import contextmanager

import psycopg
from alembic import command
from alembic.config import Config
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from sqlalchemy import Engine, create_engine

from backend.settings import ROOT, Settings


WORKER = "agentic-mlops-worker"  # the name of the worker's connections, which shows that it is running


def platform_engine(settings: Settings, name: str = "agentic-mlops") -> Engine:
    return create_engine(settings.db_url(settings.platform_db), pool_pre_ping=True, connect_args={"application_name": name})


def migrate(settings: Settings, erase: bool = False) -> None:
    """Bring the platform database to the latest version. `erase` drops all its tables first."""
    config = Config(toml_file=ROOT / "pyproject.toml")
    engine = platform_engine(settings)
    try:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            if erase:
                command.downgrade(config, "base")
            command.upgrade(config, "head")
    finally:
        engine.dispose()
    with checkpoints(settings) as saver:
        if erase:
            saver.conn.execute("DROP SCHEMA IF EXISTS langgraph CASCADE")
        saver.conn.execute("CREATE SCHEMA IF NOT EXISTS langgraph")
        saver.setup()


@contextmanager
def checkpoints(settings: Settings):
    """Where LangGraph remembers how far each run is. In its own schema, because LangGraph manages the tables."""
    with psycopg.connect(
        host=settings.postgres_host, port=settings.postgres_port, dbname=settings.platform_db, user="postgres",
        password=settings.postgres_password.get_secret_value(), options="-c search_path=langgraph",
        autocommit=True, row_factory=dict_row,
    ) as connection:
        yield PostgresSaver(connection)
