"""The platform API, from the outside. The runtime behind it has its own tests."""
import json
import threading
import time
from contextlib import contextmanager
from uuid import UUID, uuid4

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from running import GOAL, GOOD, free_port, get_run, make_project, tool, wait_until
from sqlalchemy import func, select, update
from test_stages import SCRIPT, begin, deployed, plant  # noqa: F401  plant is a fixture

from backend.api.app import create_app
from backend.aws.bootstrap import DEMO_SECRET
from backend.aws.clients import NoCredentials, platform_client
from backend.db.engine import WORKER, platform_engine
from backend.db.models import AgentEvent, AuditLog, Connector, GroundTruth, ModelVersion, MonitorReport, PredictionLog, Project
from backend.runtime import monitoring, runs

ASK = {**GOOD, "supervisor.clarify": [tool("ask_user", questions=["Which table?"]), {"text": "clear"}]}


@pytest.fixture
def api(world):
    return client(world)


def client(world, deployment=None, **options):
    return TestClient(create_app(world.env, deployment), base_url=world.env.api_url, **options)


def ok(reply, status=200):
    assert reply.status_code == status, reply.text
    return reply.json() if reply.content else None


def refused(reply, status, *texts):
    assert reply.status_code == status, reply.text
    assert set(reply.json()) == {"detail"}
    for text in texts:
        assert text in reply.json()["detail"]


def mine(rows, run_id):
    return [r for r in rows if r["run_id"] == str(run_id)]


def new_project(world):
    with world.sessions.begin() as db:
        project = Project(name=f"{world.env.resource_prefix}{uuid4()}")
        db.add(project)
        db.flush()
        return project.id


def parse(text):
    """Server-sent events as (event, id, data)."""
    found = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.split("\n") if not line.startswith(":"))
        if fields:
            found.append((fields["event"], int(fields.get("id", 0)), json.loads(fields["data"])))
    return found


# A run, from the request to the approved plan

def test_a_run_from_request_to_approved_plan(world, api):
    world.script = ASK
    project = make_project(world.env, world.sessions, f"p-{uuid4()}")
    run_id = ok(api.post(f"/api/projects/{project}/requests", json={"text": "  predict churn  "}), 201)["run_id"]
    world.go(run_id)
    question = mine(ok(api.get("/api/questions")), run_id)[0]
    assert question["text"] == "Which table?" and question["request"] == "predict churn" and question["agent"] == "supervisor"
    refused(api.post(f"/api/questions/{question['id']}/answer", json={"text": "   "}), 422)
    ok(api.post(f"/api/questions/{question['id']}/answer", json={"text": "customers"}), 204)
    refused(api.post(f"/api/questions/{question['id']}/answer", json={"text": "again"}), 409, "already answered")
    assert mine(ok(api.get("/api/questions")), run_id) == []
    assert ok(api.get(f"/api/runs/{run_id}/questions"))[0]["answer"] == "customers"

    world.go(run_id)
    approval = mine(ok(api.get("/api/approvals")), run_id)[0]
    run = ok(api.get(f"/api/runs/{run_id}"))
    assert run["status"] == "awaiting_plan_approval" and not run["ended"] and run["plan"]["approved_at"] is None
    assert run["plan"]["goal"]["target_column"] == "churned" and approval["payload"]["graph"]["stages"][0]["key"] == "snapshot"
    assert [s["stage_key"] for s in run["stages"]] == ["clarify", "discover", "check_data", "plan"]
    assert {u["agent"]: u["tool_calls"] for u in run["usage"]} == {"supervisor": 2, "discovery": 2}  # it asks again after the answer

    ok(api.post(f"/api/approvals/{approval['id']}/decision", json={"approve": True}), 204)
    refused(api.post(f"/api/approvals/{approval['id']}/decision", json={"approve": False}), 409, "already approved")
    assert mine(ok(api.get("/api/approvals?status=decided")), run_id)[0]["decision"] == "approved"
    assert world.go(run_id).status == "completed"
    run = ok(api.get(f"/api/runs/{run_id}"))
    assert run["ended"] and run["plan"]["approved_by"].startswith("user:") and run["approvals"][0]["decided_at"]
    assert run_id in [r["id"] for r in ok(api.get(f"/api/projects/{project}/runs"))]


def test_a_comment_asks_for_another_plan(world, api):
    run_id = world.start(GOOD, goal=GOAL, plan=False)
    world.go(run_id)
    first = mine(ok(api.get("/api/approvals")), run_id)[0]
    ok(api.post(f"/api/approvals/{first['id']}/decision", json={"approve": False, "comment": "Fewer trials"}), 204)
    world.go(run_id)
    second = mine(ok(api.get("/api/approvals")), run_id)[0]
    assert second["payload"]["version"] == 2 and ok(api.get(f"/api/runs/{run_id}"))["plan"]["version"] == 2


def test_cancelling(world, api):
    run_id = world.start()
    ok(api.post(f"/api/runs/{run_id}/cancel"), 204)
    ok(api.post(f"/api/runs/{run_id}/cancel"), 204)
    assert get_run(world.sessions, run_id).status == "cancelled"
    with world.sessions() as db:
        assert db.scalar(select(func.count()).select_from(AuditLog).where(
            AuditLog.action == "run.cancelled", AuditLog.detail["run_id"].astext == str(run_id))) == 1


# Live updates

def test_events_of_a_finished_run_can_be_continued(world, api):
    run_id = world.start(GOOD, goal=GOAL)
    assert world.go(run_id).status == "completed"
    seen = parse(api.get(f"/api/runs/{run_id}/events").text)
    events = [e for e in seen if e[0] == "agent"]
    ids = [number for _, number, _ in events]
    assert ids == sorted(set(ids)) and len(ids) > 5 and seen[-1][0] == "end"
    assert {"tool_call", "tool_result", "handoff"} <= {data["kind"] for _, _, data in events}
    rest = parse(api.get(f"/api/runs/{run_id}/events", headers={"Last-Event-ID": str(ids[2])}).text)
    assert [number for name, number, _ in rest if name == "agent"] == ids[3:]
    assert [e[0] for e in parse(api.get(f"/api/runs/{run_id}/events?after={ids[-1]}").text)] == ["run", "end"]


def test_more_events_than_fit_in_one_batch(world, api, monkeypatch):
    monkeypatch.setattr("backend.api.events.BATCH", 3)
    run_id = world.start()
    with world.sessions.begin() as db:
        db.add_all([AgentEvent(run_id=run_id, agent="discovery", kind="error", payload={"error": str(n)}) for n in range(7)])
    runs.cancel(world.sessions, run_id, "amy")
    seen = parse(api.get(f"/api/runs/{run_id}/events").text)
    assert [d["payload"]["error"] for name, _, d in seen if name == "agent"] == [str(n) for n in range(7)]


@contextmanager
def served(settings):
    config = settings.model_copy(update={"api_url": f"http://127.0.0.1:{free_port()}"})
    server = uvicorn.Server(uvicorn.Config(create_app(config), port=int(config.api_url[-5:].strip(":")), log_level="warning",
                                           timeout_graceful_shutdown=1))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        wait_until(lambda: server.started)
        yield config.api_url
    finally:
        server.should_exit = True
        thread.join(15)
        assert not thread.is_alive()


def test_events_arrive_while_the_run_goes_on(world):
    run_id = world.start()
    with served(world.env) as url, httpx.stream("GET", f"{url}/api/runs/{run_id}/events", trust_env=False, timeout=20) as reply:
        lines = (line for line in reply.iter_lines() if line)
        assert next(lines) == "event: run"
        started = time.monotonic()
        with world.sessions.begin() as db:
            db.add(AgentEvent(run_id=run_id, agent="discovery", kind="error", payload={"error": "live"}))
        assert next(line for line in lines if "live" in line)
        assert time.monotonic() - started < 5
        runs.cancel(world.sessions, run_id, "amy")
        assert next(line for line in lines if line == "event: end")


def test_an_open_page_does_not_keep_the_api_from_stopping(world):
    run_id = world.start()
    with served(world.env) as url:
        listening = httpx.Client(trust_env=False).stream("GET", f"{url}/api/runs/{run_id}/events", timeout=20)
        listening.__enter__()
        started = time.monotonic()
    assert time.monotonic() - started < 10


# Wrong input

def test_things_that_do_not_exist(api):
    nobody = uuid4()
    for path in (f"projects/{nobody}/runs", f"projects/{nobody}/models", f"runs/{nobody}", f"runs/{nobody}/events", "nothing"):
        refused(api.get(f"/api/{path}"), 404, "There is no such")
    for path in (f"runs/{nobody}/cancel", f"models/{nobody}/rollback", f"models/{nobody}/drift-checks", f"connectors/{nobody}/probe"):
        refused(api.post(f"/api/{path}"), 404, "There is no such")
    refused(api.post(f"/api/approvals/{nobody}/decision", json={"approve": True}), 409, "no such approval")
    refused(api.post(f"/api/questions/{nobody}/answer", json={"text": "x"}), 409, "no such question")


def test_a_request_needs_text_and_a_data_source(world, api):
    project = new_project(world)
    refused(api.post(f"/api/projects/{project}/requests", json={"text": "predict"}), 409, "Connect a data source first")
    refused(api.post(f"/api/projects/{project}/requests", json={"text": " "}), 422, "text")
    refused(api.post(f"/api/projects/{project}/requests", json={"text": "x" * 2001}), 422, "text")
    refused(api.post(f"/api/projects/{project}/requests", json={"text": "x", "user": "root"}), 422, "user")


def test_other_websites_are_refused(world, api):
    run_id = world.start()
    evil = {"origin": "https://evil.example"}
    refused(api.post(f"/api/runs/{run_id}/cancel", headers=evil), 403, "other websites")
    refused(api.post(f"/api/runs/{run_id}/cancel", headers={"origin": "null"}), 403)
    refused(api.get("/api/projects", headers={"host": "evil.example:8000"}), 400, "Unknown host")
    assert get_run(world.sessions, run_id).status != "cancelled"
    reply = api.get("/api/projects", headers=evil)
    assert "access-control-allow-origin" not in reply.headers and "frame-ancestors 'none'" in reply.headers["content-security-policy"]
    ok(api.post(f"/api/runs/{run_id}/cancel", headers={"origin": world.env.ui_dev_url}), 204)


def test_an_unknown_address_shows_the_ui(world, tmp_path):
    world.env.ui_dir = tmp_path
    assert "npm run build" in client(world).get("/runs/1").text
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "a.js").write_text("1")
    (tmp_path / "index.html").write_text("<p>the ui</p>")
    api = client(world)
    assert api.get("/").text == api.get("/runs/1").text == api.get("/../../.env").text == "<p>the ui</p>"
    assert api.get("/assets/a.js").text == "1" and api.get("/assets/..%2F..%2F.env").status_code == 404


# Connectors

@pytest.fixture
def login(env):
    return json.loads(platform_client("secretsmanager", env).get_secret_value(SecretId=env.name(DEMO_SECRET))["SecretString"])


def test_connecting_a_data_source(world, api, login):
    project = new_project(world)
    fields = ok(api.get("/api/connectors/catalog"))[0]
    assert fields["impl"] == "postgres" and "password" in fields["config_schema"]["properties"]
    bad = ok(api.post(f"/api/projects/{project}/connectors", json={"impl": "postgres", "config": {**login, "password": "wrong"}}), 201)
    assert bad["status"] == "failed" and bad["checks"][0]["allowed"] is False
    refused(api.post(f"/api/projects/{project}/connectors", json={"impl": "postgres", "config": login}), 409, "already has a connector")
    good = ok(api.put(f"/api/connectors/{bad['id']}", json={"config": login}))
    assert good["status"] == "connected" and {"permission": "read_only_login", "allowed": True, "detail": ""} in good["checks"]
    assert ok(api.post(f"/api/connectors/{bad['id']}/probe")) == good
    everything = api.get(f"/api/projects/{project}/connectors").text
    assert login["password"] not in everything and "config_ref" not in everything


def test_errors_never_repeat_the_password(world, api, login):
    project, secret = new_project(world), "hunter2-hunter2"
    for config in ({"password": secret}, {**login, "port": secret}, {**login, "passwort": secret}):
        reply = api.post(f"/api/projects/{project}/connectors", json={"impl": "postgres", "config": config})
        refused(reply, 422)
        assert secret not in reply.text
    reply = api.post(f"/api/projects/{project}/connectors", json={"impl": "postgres", "config": secret})
    assert reply.status_code == 422 and secret not in reply.text
    refused(api.post(f"/api/projects/{project}/connectors", json={"impl": "oracle", "config": {}}), 422, "unknown connector 'oracle'")
    assert ok(api.get(f"/api/projects/{project}/connectors")) == []


def test_a_new_login_leaves_the_shared_demo_login_alone(world, api, login):
    world.start()
    row = ok(api.get(f"/api/projects/{world.project}/connectors"))[0]
    ok(api.put(f"/api/connectors/{row['id']}", json={"config": {**login, "sslmode": "disable"}}))
    with world.sessions() as db:
        assert db.get_one(Connector, UUID(row["id"])).config_ref == world.env.name(f"connectors/{row['id']}")
    saved = platform_client("secretsmanager", world.env).get_secret_value(SecretId=world.env.name(DEMO_SECRET))["SecretString"]
    assert json.loads(saved) == login


# Models

def test_experiments_and_models(plant):  # noqa: F811
    version = deployed(plant)
    api = client(plant)
    found = ok(api.get(f"/api/projects/{plant.project}/experiments"))
    assert [(t["name"], t["chosen"]) for t in found[0]["trials"]] == [("linear-1", True)]
    assert found[0]["metric"] == "average_precision" and found[0]["test_scores"]["baseline"] == {"average_precision": 0.25}
    assert found[0]["trials"][0]["mlflow_url"].startswith(f"{plant.env.mlflow_url}/#/experiments/1/runs/")
    model = ok(api.get(f"/api/projects/{plant.project}/models"))[0]
    assert model["status"] == "champion" and not model["can_roll_back"] and model["id"] == str(version.id)
    assert model["example_url"].endswith(version.mlflow_model) and "monthly_usage" in model["example_body"]["rows"][0]["features"]
    refused(api.post(f"/api/models/{version.id}/rollback"), 409, "no earlier version")


def test_rolling_back_once_per_click(plant):  # noqa: F811
    first = deployed(plant)
    with plant.sessions.begin() as db:  # as if a second version had replaced it
        db.execute(update(ModelVersion).where(ModelVersion.id == first.id).values(status="archived"))
        db.flush()
        second = ModelVersion(project_id=first.project_id, mlflow_model=first.mlflow_model, version=2, status="champion", metrics=first.metrics,
                              bundle={**first.bundle, "version": 2}, trial_id=first.trial_id, monitoring=first.monitoring, deployed_at=func.now())
        db.add(second)
        db.flush()
        second_id = second.id
    api = client(plant, plant.graph._deployment)
    assert [m["can_roll_back"] for m in ok(api.get(f"/api/projects/{plant.project}/models"))] == [True, False]
    assert ok(api.post(f"/api/models/{second_id}/rollback")) == {"model": first.mlflow_model, "version": 1, "warning": None}
    refused(api.post(f"/api/models/{second_id}/rollback"), 409, "not in use")
    assert plant.tracking.champion == 1


# Monitoring

def test_monitoring_shows_checks_and_service(plant, monkeypatch):  # noqa: F811
    version, api = deployed(plant), client(plant)
    with plant.sessions.begin() as db:
        db.add_all([PredictionLog(model_version_id=version.id, entity_id=str(n), features={}, prediction=0.5, latency_ms=n) for n in range(1, 101)])
        db.add(PredictionLog(model_version_id=version.id, entity_id="old", features={}, prediction=0.5, latency_ms=1,
                             ts=func.now() - monitoring.timedelta(days=3)))
        drift = {"rows": 300, "columns": [{"column": "plan", "psi": 0.4, "drifted": True}], "drift_share": 0.5, "limit": 0.3}
        db.add(MonitorReport(model_version_id=version.id, kind="drift", payload=drift, breached=True, ts=func.now() - monitoring.timedelta(hours=1)))
        db.add(MonitorReport(model_version_id=version.id, kind="drift", payload={"skipped": "Only 3"}, breached=False))
    monitoring.metric(plant.env, "PredictionErrors", version.id, 2, "Count")
    model = ok(api.get(f"/api/projects/{plant.project}/monitoring"))[0]
    assert model["drift"]["payload"] == drift and len(model["history"]) == 2 and model["performance"] is None
    assert len(model["service"]) == 24 and sum(b["predictions"] for b in model["service"]) == 100
    used = next(b for b in model["service"] if b["predictions"])
    assert 45 <= used["latency_ms"] <= 56 and 90 <= used["latency_p95_ms"] <= 100
    assert sum(b["errors"] for b in model["service"]) == 2 and {a["name"] for a in model["alarms"]} == {"DriftShare", "PredictionErrors"}
    week = ok(api.get(f"/api/projects/{plant.project}/monitoring?days=7"))[0]["service"]
    assert len(week) == 7 and sum(b["predictions"] for b in week) == 101

    def unreachable(*_):
        raise NoCredentials("the emulator is down")
    monkeypatch.setattr("backend.api.views.platform_client", unreachable)
    model = ok(api.get(f"/api/projects/{plant.project}/monitoring"))[0]
    assert model["alarms"] is None and {b["errors"] for b in model["service"]} == {None}
    monkeypatch.setattr("backend.runtime.monitoring.platform_client", unreachable)
    refused(api.post(f"/api/models/{version.id}/drift-checks"), 503, "AWS cannot be reached")


def test_checking_now(plant):  # noqa: F811
    version, api = deployed(plant), client(plant)
    ok(api.post(f"/api/models/{version.id}/drift-checks"), 202)
    while plant.worker.poll_monitor():
        pass
    assert "Only 0 recent predictions" in ok(api.get(f"/api/projects/{plant.project}/monitoring"))[0]["history"][0]["payload"]["skipped"]


def test_uploading_outcomes(plant):  # noqa: F811
    version, api = deployed(plant), client(plant)

    def send(*rows):
        return api.post(f"/api/models/{version.id}/ground-truth", json={"rows": [{"entity_id": e, "actual": a} for e, a in rows]})
    assert ok(send(("1", "0"), ("2", "1")), 201) == {"rows": 2}
    assert ok(send(("2", "0"), ("3", "1")), 201) == {"rows": 2}
    refused(send(("4", "1"), ("5", "maybe")), 422, "'maybe' for 5", "0, 1")
    refused(send(), 422)
    with plant.sessions() as db:
        assert dict(db.execute(select(GroundTruth.entity_id, GroundTruth.actual)).all()) == {"1": 0, "2": 0, "3": 1}
    assert ok(api.get(f"/api/projects/{plant.project}/monitoring"))[0]["outcomes"] == 3


# Platform

def test_services_that_run_are_shown(world, api):
    def state():
        return {s["name"]: s["ok"] for s in ok(api.get("/api/platform/services"))}
    assert state()["Worker"] is False and state()["AWS Emulator"] is True
    engine = platform_engine(world.env, WORKER)
    with engine.connect():
        assert state()["Worker"] is True
    engine.dispose()


def test_settings_page(api):
    shown = ok(api.get("/api/platform"))
    assert shown["aws_mode"] == "emulator" and shown["llm_provider"] == "fake"
    assert {"name": "deploy", "tier": "T4", "agents": []} in shown["tools"]


def test_without_a_database(world):
    broken = client(type("W", (), {"env": world.env.model_copy(update={"postgres_port": free_port()})}))
    refused(broken.get("/api/projects"), 503, "database")
