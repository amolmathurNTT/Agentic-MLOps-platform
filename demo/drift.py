"""Lets different customers arrive: python -m demo.drift

Needs a deployed demo model (see demo.run), and the worker, the agent service and the prediction API.
Asks the model about 1000 customers who use the product less, adds them to the source table together with their
outcomes, and starts a check. `python -m demo.seed` brings the original table back.
"""
import csv
import sys
import time

import psycopg
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from backend.db.engine import platform_engine
from backend.db.models import ModelVersion, MonitorReport, Run
from backend.local_http import http
from backend.runtime.monitoring import request_check
from backend.settings import get_settings

from .generate import COLUMNS, FOLDER
from .run import follow


def main() -> None:
    settings = get_settings()
    sessions = sessionmaker(platform_engine(settings), expire_on_commit=False)
    with sessions() as db:
        model = db.scalar(select(ModelVersion).where(ModelVersion.status == "champion", ModelVersion.monitoring.is_not(None))
                          .order_by(ModelVersion.deployed_at.desc()).limit(1))
        last = db.scalar(select(MonitorReport.ts).order_by(MonitorReport.ts.desc()).limit(1))
    if model is None:
        sys.exit("No model is in use yet. Run demo.run first and approve the deployment.")
    names = [c["name"] for c in model.bundle["signature"]]
    with (FOLDER / "drifted.csv").open(encoding="utf-8", newline="") as file:
        customers = list(csv.DictReader(file))
    for start in range(0, len(customers), 250):
        rows = [{"entity_id": c["customer_id"], "features": {n: c[n] or None for n in names}} for c in customers[start:start + 250]]
        reply = http.post(f"{settings.prediction_api_url}/predict/{model.mlflow_model}", json={"rows": rows}, timeout=120)
        reply.raise_for_status()
    first = reply.json()["predictions"][0]
    print(f"{len(customers)} predictions from version {model.version}, for example: {first}")
    with psycopg.connect(host=settings.postgres_host, port=settings.postgres_port, dbname=settings.source_db, user="postgres",
                         password=settings.postgres_password.get_secret_value()) as db:
        db.execute("DELETE FROM demo.customers WHERE customer_id = ANY(%s)", [[int(c["customer_id"]) for c in customers]])
        with db.cursor() as cursor, cursor.copy(f"COPY demo.customers ({', '.join(COLUMNS)}) FROM STDIN") as copy:
            for customer in customers:
                copy.write_row([customer[c] or None for c in COLUMNS])
    time.sleep(2)  # predictions are logged after they were answered
    request_check(settings, model.id)
    print("Checking the model...")
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        with sessions() as db:
            newer = MonitorReport.model_version_id == model.id, *([MonitorReport.ts > last] if last else [])
            reports = [r for r in db.scalars(select(MonitorReport).where(*newer).order_by(MonitorReport.ts)) if "skipped" not in r.payload]
            run_id = db.scalar(select(Run.id).where(Run.parent_run_id == model.run_id).order_by(Run.enqueued_at.desc()).limit(1))
        if any(r.kind == "performance" for r in reports):
            break
        time.sleep(1)
    else:
        sys.exit("No check within 3 minutes. Is the worker running?")
    for report in reports:
        print(f"{report.kind}: {'limit passed' if report.breached else 'fine'} {report.payload}")
    time.sleep(2)
    if run_id is None:
        with sessions() as db:
            run_id = db.scalar(select(Run.id).where(Run.parent_run_id == model.run_id).order_by(Run.enqueued_at.desc()).limit(1))
    if run_id is None:
        print("No reason to train again.")
    else:
        follow(settings, sessions, run_id)


if __name__ == "__main__":
    main()
