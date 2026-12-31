"""The whole way: from an approved plan to a deployed model, predictions, drift, a new model, and back."""
import csv
import json

import psycopg
import pytest
import yaml
from fastapi.testclient import TestClient
from running import GOAL, get_run, get_task
from sqlalchemy import func, select

from backend.aws.clients import platform_client
from backend.db.models import Artifact, AuditLog, ModelVersion, MonitorReport, PredictionLog, Run, StageExecution, Trial
from backend.guardrails.approvals import pending
from backend.prediction_api.app import create_app
from backend.runtime import monitoring, runs
from backend.runtime.monitoring import request_check
from backend.settings import ROOT
from demo.generate import COLUMNS

CHURN = yaml.safe_load((ROOT / "configs/fake_llm/churn.yaml").read_text(encoding="utf-8"))


def approve(world, run_id, kind, yes=True):
    run = world.go(run_id)
    with world.sessions() as db:
        found = [a for a in pending(db) if a.run_id == run_id]
    assert [a.kind for a in found] == [kind], (run.status, run.message, [(a.kind, a.requested_payload) for a in found])
    runs.answer(world.env, world.sessions, found[0].id, yes, "amy")
    return found[0].requested_payload


def results(world, run_id):
    with world.sessions() as db:
        return {e.stage_key: e.result for e in db.scalars(select(StageExecution).where(StageExecution.run_id == run_id))}


def features(row):
    return {name: row[name] or None for name in ("signup_date", "plan", "monthly_usage", "support_tickets")}


def read(name):
    with (ROOT / "demo" / name).open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def add_customers(settings, rows):
    with psycopg.connect(host=settings.postgres_host, port=settings.postgres_port, dbname=settings.source_db, user="postgres",
                         password=settings.postgres_password.get_secret_value()) as db:
        with db.cursor() as cursor, cursor.copy(f"COPY demo.customers ({', '.join(COLUMNS)}) FROM STDIN") as copy:
            for row in rows:
                copy.write_row([row[c] or None for c in COLUMNS])


def test_from_request_to_retrained_model(factory):
    world = factory
    run_id = world.start(CHURN, goal=GOAL, plan=False)
    approve(world, run_id, "plan")
    shown = approve(world, run_id, "deploy")["args"]
    run = world.go(run_id)
    assert run.status == "completed" and "is in use" in run.message, (run.status, run.message)
    done = results(world, run_id)
    print(json.dumps({k: done[k] for k in ("split", "measure", "register", "deploy", "monitor_setup")}, indent=1))
    assert done["split"]["train_rows"] == 4000 and done["split"]["test_rows"] == 1000
    assert {c["name"] for c in done["split"]["signature"]} == {"signup_date", "plan", "monthly_usage", "support_tickets"}
    assert shown["scores"]["candidate"]["average_precision"] > shown["scores"]["baseline"]["average_precision"] + 0.1
    with world.sessions() as db:
        first = db.scalars(select(ModelVersion).where(ModelVersion.run_id == run_id)).one()
        assert (first.status, first.version, first.approved_by) == ("champion", 1, "user:amy")
        assert [t.name for t in db.scalars(select(Trial).where(Trial.run_id == run_id).order_by(Trial.created_at))] == [
            "linear-1", "linear-2", "gradient_boosting-1", "gradient_boosting-2"]
        assert db.scalar(select(func.count()).select_from(Artifact).where(Artifact.run_id == run_id)) == 7
        assert db.scalar(select(AuditLog).where(AuditLog.action == "model.deployed", AuditLog.target == first.mlflow_model))

    # Predictions
    api = TestClient(create_app(world.env))
    url = f"/predict/{first.mlflow_model}"
    risky, loyal = ({"signup_date": "2026-11-01", "plan": "basic", "monthly_usage": 5, "support_tickets": 9},
                    {"signup_date": "2022-11-01", "plan": "premium", "monthly_usage": 95, "support_tickets": 0})
    reply = api.post(url, json={"rows": [{"entity_id": "a", "features": risky}, {"entity_id": "b", "features": loyal}]}).json()
    assert reply["version"] == 1 and [p["label"] for p in reply["predictions"]] == ["1", "0"], reply

    # Too little use is no reason to worry
    request_check(world.env, first.id)
    assert world.worker.poll_monitor()
    with world.sessions() as db:
        assert "Only 2 recent predictions" in db.scalar(select(MonitorReport.payload)).get("skipped")

    # Other customers arrive
    new = read("drifted.csv")
    for start in range(0, len(new), 250):
        rows = [{"entity_id": r["customer_id"], "features": features(r)} for r in new[start:start + 250]]
        assert api.post(url, json={"rows": rows}).status_code == 200
    add_customers(world.env, new)
    request_check(world.env, first.id)
    request_check(world.env, first.id)  # twice, as when an alarm and the schedule fall together
    assert world.worker.poll_monitor() and world.worker.poll_monitor()
    with world.sessions() as db:
        assert db.scalar(select(func.count()).select_from(PredictionLog)) == 1002
        [again] = db.scalars(select(Run).where(Run.parent_run_id == run_id)).all()
        reports = {r.kind: r for r in db.scalars(select(MonitorReport).order_by(MonitorReport.ts))}
    print({k: r.payload for k, r in reports.items()})
    drifted = {c["column"] for c in reports["drift"].payload["columns"] if c["drifted"]}
    assert reports["drift"].breached and drifted == {"monthly_usage", "plan"} and reports["performance"].payload["rows"] == 1000

    # Training again
    asked = approve(world, again.id, "start_retrain")["args"]
    assert asked["advice"]["retrain"] and asked["report"]["drift"]["limit_passed"]
    run = world.go(again.id)
    done = results(world, again.id)
    print(json.dumps(done["measure"], indent=1), run.status, run.message)
    assert done["split"]["champion"] == str(first.id) and done["measure"]["model_in_use"] == 1
    assert done["check_data"]["rows"] == 6000
    if done["measure"]["good_enough"]:
        approve(world, again.id, "deploy")
        assert world.go(again.id).status == "completed"
    else:
        assert run.status == "completed" and "No model was put into use" in run.message


def test_a_better_model_replaces_the_old_one_and_can_be_taken_back(factory):
    """New customers behave the other way round: those with many tickets stay. Only a new model can know that."""
    world = factory
    run_id = world.start(CHURN, goal=GOAL, plan=False)
    approve(world, run_id, "plan")
    approve(world, run_id, "deploy")
    assert world.go(run_id).status == "completed"
    with world.sessions() as db:
        first = db.scalars(select(ModelVersion).where(ModelVersion.run_id == run_id)).one()
    new = [{**row, "customer_id": str(200_000 + copy * 1000 + i), "churned": str(int(int(row["support_tickets"] or 0) < 1)), "cancel_date": ""}
           for copy in range(4) for i, row in enumerate(read("drifted.csv"))]
    api = TestClient(create_app(world.env))
    for start in range(0, 1000, 500):
        rows = [{"entity_id": r["customer_id"], "features": features(r)} for r in new[start:start + 500]]
        assert api.post(f"/predict/{first.mlflow_model}", json={"rows": rows}).status_code == 200
    add_customers(world.env, new)
    again = world.worker.monitoring.check(first.id)
    with world.sessions() as db:
        quality = db.scalar(select(MonitorReport).where(MonitorReport.model_version_id == first.id, MonitorReport.kind == "performance"))
    assert quality.breached, quality.payload
    approve(world, again, "start_retrain")
    shown = approve(world, again, "deploy")["args"]
    print(json.dumps({k: shown[k] for k in ("scores", "comparison")}, indent=1))
    assert shown["replaces_version"] == 1 and shown["comparison"]["champion"]["clearly_better"]
    assert world.go(again).status == "completed"

    ask = lambda: api.post(f"/predict/{first.mlflow_model}", json={"rows": [{"features": features(new[0])}]}).json()["version"]  # noqa: E731
    assert ask() == 2
    world.worker._graph._deployment.rollback(first.mlflow_model, "user:amy")
    assert ask() == 1
