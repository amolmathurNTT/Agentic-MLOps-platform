"""Tests Postgres, MLflow and AWS Emulator together, the way the worker will use them.

From the project root:
  uv run --no-project --with mlflow-skinny==3.19.0 --with scikit-learn --with skops --with pandas \
    --with boto3 --with "psycopg[binary]" python infra/test_stack.py [--recovery]

--recovery also restarts the emulator, which erases everything stored in it.
"""
import os
import subprocess
import sys
import time
import uuid
from importlib.metadata import version
from pathlib import Path

os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
os.environ.setdefault("MLFLOW_UV_AUTO_DETECT", "false")  # else models inherit the whole platform's packages
os.environ.setdefault("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "2")

import mlflow
import numpy as np
import pandas as pd
import psycopg
from mlflow.models import infer_signature
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import train_test_split

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra" / "aws-emulator"))
from smoke_test import client  # noqa: E402

ENV = dict(line.split("=", 1) for line in (ROOT / ".env").read_text().split() if "=" in line)
BUCKET, NAME = "mlops-mlflow", f"churn-test-{uuid.uuid4().hex[:6]}"
mlflow.set_tracking_uri("http://127.0.0.1:5000")


def connect(db, user="postgres", key="POSTGRES_PASSWORD"):
    return psycopg.connect(host="127.0.0.1", dbname=db, user=user, password=ENV[key], autocommit=True)


def ok(text):
    print(f"PASS  {text}", flush=True)


def ensure_bucket():
    s3 = client("s3")
    if BUCKET not in [b["Name"] for b in s3.list_buckets()["Buckets"]]:
        s3.create_bucket(Bucket=BUCKET)
    return s3


def objects(s3):
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET)
    return [o["Key"] for page in pages for o in page.get("Contents", [])]


def test_source_database():
    rng = np.random.default_rng(42)
    frame = pd.DataFrame({"usage": rng.normal(50, 15, 1000), "tickets": rng.poisson(2, 1000)})
    frame["churned"] = (frame.tickets * 8 - frame.usage + rng.normal(0, 10, 1000) > -30).astype(int)
    table = NAME.replace("-", "_")
    with connect("source") as db:
        db.execute(f"CREATE TABLE {table} (usage float8, tickets int, churned int, note text)")
        with db.cursor() as cur:
            cur.executemany(f"INSERT INTO {table} VALUES (%s, %s, %s, 'O''Brien')", frame.values.tolist())
    try:
        with connect("source", "source_reader", "SOURCE_RO_PASSWORD") as db:
            tables = [r[0] for r in db.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")]
            assert table in tables, tables
            rows = db.execute(f"SELECT usage, tickets, churned FROM {table}").fetchall()
            try:
                db.execute(f"DELETE FROM {table}")
            except psycopg.errors.InsufficientPrivilege:
                pass
            else:
                raise AssertionError("the read-only user could delete rows")
    finally:
        with connect("source") as db:
            db.execute(f"DROP TABLE {table}")
    ok("source database: read-only user finds the table, reads it and cannot change it")
    return pd.DataFrame(rows, columns=["usage", "tickets", "churned"])


def test_model_lifecycle(data):
    s3 = ensure_bucket()
    train, test = train_test_split(data, test_size=0.25, random_state=42, stratify=data.churned)
    features = ["usage", "tickets"]
    model = LogisticRegression().fit(train[features], train.churned)
    auc = roc_auc_score(test.churned, model.predict_proba(test[features])[:, 1])
    mlflow.set_experiment(NAME)
    with mlflow.start_run() as run:
        mlflow.log_param("algorithm", "logistic_regression")
        mlflow.log_metric("auc", auc)
        # Explicit requirements: otherwise MLflow starts a second Python to guess them, which is slow.
        mlflow.sklearn.log_model(
            model, name="model", registered_model_name=NAME,
            signature=infer_signature(test[features], model.predict(test[features])),
            pip_requirements=[f"{p}=={version(p)}" for p in ("scikit-learn", "skops", "pandas", "numpy")],
        )
    api = mlflow.MlflowClient()
    assert abs(api.get_run(run.info.run_id).data.metrics["auc"] - auc) < 1e-9
    api.set_registered_model_alias(NAME, "champion", "1")
    keys = objects(s3)
    assert any(k.endswith("MLmodel") for k in keys), keys
    ok(f"MLflow: run logged (AUC {auc:.2f}), model registered, {len(keys)} files in emulator S3")
    expected = model.predict(test[features])
    check_champion(test[features], expected)
    ok("MLflow: champion reloaded through the server, predictions identical")
    with connect("mlflow") as db:
        assert db.execute("SELECT count(*) FROM registered_models WHERE name = %s", [NAME]).fetchone()[0] == 1
    ok("MLflow: registry stored in Postgres")
    return test[features], expected


def check_champion(features, expected):
    loaded = mlflow.sklearn.load_model(f"models:/{NAME}@champion")
    assert (loaded.predict(features) == expected).all()


def test_recovery(features, expected):
    s3 = client("s3")
    mirror = {k: s3.get_object(Bucket=BUCKET, Key=k)["Body"].read() for k in objects(s3)}
    start = time.time()
    compose = ["docker-compose", "--env-file", ".env", "-f", "infra/compose.yml"]
    env = {"DOCKER_HOST": "npipe:////./pipe/docker_engine", **os.environ}
    subprocess.run([*compose, "restart", "-t", "3", "aws-emulator"], cwd=ROOT, env=env, check=True, capture_output=True)
    subprocess.run([*compose, "up", "-d", "--no-build", "--wait"], cwd=ROOT, env=env, check=True, capture_output=True)
    print(f"      emulator and MLflow back after {time.time() - start:.0f}s")
    assert client("s3").list_buckets()["Buckets"] == []
    assert mlflow.MlflowClient().get_model_version_by_alias(NAME, "champion").version == "1"
    ok("recovery: emulator S3 is empty, but Postgres still has the registry")
    s3 = ensure_bucket()
    for key, body in mirror.items():
        s3.put_object(Bucket=BUCKET, Key=key, Body=body)
    check_champion(features, expected)
    ok(f"recovery: {len(mirror)} files restored from the copy, champion works again")


if __name__ == "__main__":
    inputs = test_model_lifecycle(test_source_database())
    if "--recovery" in sys.argv:
        test_recovery(*inputs)
