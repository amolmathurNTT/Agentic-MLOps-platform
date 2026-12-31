"""Loads demo/churn.csv into the source database, replacing the old copy: python -m demo.seed"""
from pathlib import Path

import psycopg

from backend.settings import Settings, get_settings

CHURN = Path(__file__).parent / "churn.csv"


def seed(settings: Settings) -> int:
    with psycopg.connect(host=settings.postgres_host, port=settings.postgres_port, dbname=settings.source_db,
                         user="postgres", password=settings.postgres_password.get_secret_value()) as db:
        db.execute("DROP SCHEMA IF EXISTS demo CASCADE")
        db.execute("CREATE SCHEMA demo")
        db.execute("""CREATE TABLE demo.customers (
            customer_id integer PRIMARY KEY, signup_date date NOT NULL, plan text NOT NULL,
            monthly_usage double precision, support_tickets integer, cancel_date date, churned integer NOT NULL)""")
        with db.cursor() as cursor, cursor.copy("COPY demo.customers FROM STDIN (FORMAT csv, HEADER match)") as copy:
            copy.write(CHURN.read_bytes())
        db.execute("GRANT USAGE ON SCHEMA demo TO source_reader")
        db.execute("GRANT SELECT ON ALL TABLES IN SCHEMA demo TO source_reader")
        return db.execute("SELECT count(*) FROM demo.customers").fetchone()[0]


if __name__ == "__main__":
    print(f"loaded {seed(get_settings())} customers")
