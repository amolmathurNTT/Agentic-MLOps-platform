"""What happens when things go wrong while the plan runs. The data work is scripted here; test_build.py does it for real."""

import pytest
from fastapi.testclient import TestClient
from running import GOAL, GOOD, get_run, get_task, plan_draft, tool
from sqlalchemy import func, select, update
from test_build import approve, results

from backend.aws.clients import platform_client
from backend.db.models import AuditLog, ModelVersion, MonitorReport, PredictionLog, Run, StageExecution, Trial
from backend.integrations.base import ConnectorError
from backend.prediction_api.app import create_app
from backend.runtime import monitoring, runs
from backend.runtime.lab import Lab
from backend.runtime.monitoring import request_check
from backend.sandbox import SandboxError

OK = {"status": "ok", "findings": [], "recommendations": [], "open_questions": []}
SCRIPT = {
    **GOOD, "supervisor.plan.result": [{"data": plan_draft({"train": {"settings": [{"name": "max_trials", "value": "3"}]}})}],
    "discovery.validate": [tool("validate"), {"text": "x"}], "discovery.validate.result": [{"data": {**OK, "excluded_columns": []}}],
    "training.features": [{"text": "x"}], "training.features.result": [{"data": {**OK, "code": ""}}],
    "training.train": [tool("fit", algorithm="linear", settings=[{"C": 1}]), {"text": "x"}],
    "training.train.result": [{"data": {**OK, "best_trial": "linear-1", "reason": "x"}}],
    "evaluation": [tool("query"), {"text": "x"}], "evaluation.result": [{"data": {**OK, "recommend": True, "summary": "Good."}}],
    "supervisor.retrain": [{"text": "x"}], "supervisor.retrain.result": [{"data": {"retrain": True, "summary": "Changed."}}]}
SIGNATURE = [{"name": "monthly_usage", "kind": "number"}, {"name": "plan", "kind": "category"}, {"name": "signup_date", "kind": "date"}]
REPORT = {"rows": 5000, "columns": [{"column": c, "problems": []} for c in ("monthly_usage", "plan", "signup_date", "support_tickets")],
          "not_used": ["support_tickets"], "rows_without_outcome": 0, "repeated_ids": 0, "usable_columns": 3}


def measured(good=True):
    return {"metric": "average_precision", "compared_by": "average_precision", "test_rows": 1000, "good_enough": good, "candidate": "linear-1",
            "scores": {"candidate": {"average_precision": 0.6}, "baseline": {"average_precision": 0.25}}, "model_in_use": None,
            "comparison": {}, "checks": {"clearly_better_than_baseline": good}, "most_useful_columns": []}


class Tracking:
    def __init__(self):
        self.versions, self.champion, self.trials = {}, None, 0

    def log_trial(self, *args):
        self.trials += 1
        return f"1/{self.trials}-{id(self)}"

    def add_file(self, ref, path): ...

    def download(self, ref, name, path):
        path.write_text(ref)
        return path

    def register(self, model, ref):
        return self.versions.setdefault(ref, len(self.versions) + 1)

    def set_champion(self, model, version):
        self.champion = version


class Server:
    """Also stands in for the HTTP calls to the model."""
    def __init__(self):
        self.running, self.started, self.broken, self.gone = set(), 0, False, False

    def ensure(self, version_id, folder):
        if version_id not in self.running:
            self.started += 1
            self.running.add(version_id)
        return f"http://model/{version_id}"

    def stop(self, version_id):
        self.running.discard(version_id)

    def post(self, url, json, **_):
        import httpx
        request = httpx.Request("POST", url)
        if self.gone:
            self.gone = False
            self.running.clear()
            raise httpx.ConnectError("gone", request=request)
        return httpx.Response(500 if self.broken else 200, json=[{"value": 0.7, "label": "1"} for _ in json], request=request)


@pytest.fixture
def plant(factory, monkeypatch):
    """A World whose data work is scripted. `plant.fail[stage]` makes a stage fail that many times."""
    world, fail, calls, tracking, server = factory, {}, [], Tracking(), Server()

    def scripted(name, result):
        def work(self, run_id, *args):
            calls.append(name)
            if fail.get(name, 0):
                fail[name] -= 1
                raise SandboxError(f"{name} went wrong")
            return result() if callable(result) else result
        return work
    split = {"files": {k: f"s3://x/{k}" for k in ("train_x", "train_y", "test_x", "test_y", "test_all")}, "signature": SIGNATURE,
             "labels": ["0", "1"], "champion": None, "by_time": False}
    world.measured = measured()
    for name, result in {"snapshot": {"uri": "s3://x/y", "columns": []}, "validate": REPORT, "split": split, "try_features": None,
                         "measure": lambda: world.measured}.items():
        monkeypatch.setattr(Lab, name, scripted(name, result))

    def train(self, facts, algorithm, new):
        with world.sessions.begin() as db:
            for digest, params in new.items():
                count = db.scalar(select(func.count()).select_from(Trial).where(Trial.run_id == facts.run_id))
                db.add(Trial(run_id=facts.run_id, name=f"{algorithm}-{count + 1}", digest=digest, algorithm=algorithm, params=params,
                             scores={}, threshold=0.5, tracking_ref=tracking.log_trial()))
                db.flush()
    monkeypatch.setattr(Lab, "_train", train)
    monkeypatch.setattr("backend.local_http.http.post", server.post)
    graph = world.worker._graph
    graph._lab.tracking, graph._deployment._server = tracking, server
    world.fail, world.calls, world.tracking, world.server, world.graph = fail, calls, tracking, server, graph
    world.script = SCRIPT
    return world


def begin(world, **script):
    run_id = world.start({**SCRIPT, **{k.replace("__", "."): v for k, v in script.items()}}, goal=GOAL, plan=False)
    approve(world, run_id, "plan")
    return run_id


def deployed(world):
    run_id = begin(world)
    approve(world, run_id, "deploy")
    assert world.go(run_id).status == "completed", get_run(world.sessions, run_id).message
    return version_of(world, run_id)


def version_of(world, run_id):
    with world.sessions() as db:
        return db.scalar(select(ModelVersion).where(ModelVersion.run_id == run_id))


# Agents

@pytest.mark.parametrize("task, reply, stage, message", [
    ("training.train.result", {**OK, "best_trial": "linear-9", "reason": "x"}, "train", "There is no trial 'linear-9'. Trials so far: linear-1"),
    ("discovery.validate.result", {**OK, "excluded_columns": ["ghost"]}, "validate", "not in use: ghost"),
    ("discovery.validate.result", {**OK, "excluded_columns": ["monthly_usage", "plan", "signup_date"]}, "validate", "No columns would be left"),
])
def test_a_wrong_result_is_sent_back_and_then_stops_the_run(plant, task, reply, stage, message):
    run_id = begin(plant, **{task: [{"data": reply}]})
    assert plant.go(run_id).status == "halted"
    task = get_task(plant.sessions, run_id, stage)
    assert message in task.error and task.failures == 3


def test_an_agent_cannot_recommend_a_model_that_failed_the_checks(plant):
    plant.measured = measured(good=False)
    run_id = begin(plant)
    assert plant.go(run_id).status == "halted" and version_of(plant, run_id) is None
    assert "cannot be recommended. Not met: clearly better than baseline" in get_task(plant.sessions, run_id, "evaluate").error


def test_a_model_that_is_not_recommended_is_never_registered(plant):
    plant.measured = measured(good=False)
    run_id = begin(plant, **{"evaluation.result": [{"data": {**OK, "recommend": False, "summary": "No better than guessing."}}]})
    run = plant.go(run_id)
    assert run.status == "completed" and run.message == "No model was put into use. No better than guessing."
    assert version_of(plant, run_id) is None and plant.tracking.versions == {}


def test_a_blocked_stage_ends_the_run_with_the_reason(plant):
    found = {"kind": "data_quality", "column": None, "detail": "All dates are in the future."}
    run_id = begin(plant, **{"discovery.validate.result": [{"data": {**OK, "status": "blocked", "findings": [found], "excluded_columns": []}}]})
    run = plant.go(run_id)
    assert run.status == "completed" and run.message == "Stopped at 'validate': All dates are in the future." and "split" not in plant.calls


def test_what_breaks_the_plans_limits_is_left_out_even_if_the_agent_forgets_it(plant):
    run_id = begin(plant)
    plant.go(run_id)
    assert results(plant, run_id)["validate"]["excluded_columns"] == ["support_tickets"]


def test_trials_stay_within_the_plan(plant):
    fits = [tool("fit", algorithm="random_forest", settings=[{}]), tool("fit", algorithm="linear", settings=[{"C": 1}, {"C": 2}, {"C": 3}, {"C": 4}]),
            tool("fit", algorithm="linear", settings=[{"C": -1}]), tool("fit", algorithm="linear", settings=[{"C": 1}, {"C": 2}]),
            tool("fit", algorithm="linear", settings=[{"C": 1}]), tool("run_code", code="x"), {"text": "x"}]
    run_id = begin(plant, **{"training.train": fits})
    plant.go(run_id)
    said = str([m for t, m in plant.seen if t == "training.train.result"][0])
    for text in ("does not include 'random_forest'", "allows 3 trials. 3 are left", "greater than or equal to 0.0001", "not available in this stage"):
        assert text in said, text
    with plant.sessions() as db:  # the same settings again did not count twice
        assert db.scalar(select(func.count()).select_from(Trial).where(Trial.run_id == run_id)) == 2


# Platform stages

def test_a_hiccup_is_tried_again_without_bothering_the_user(plant):
    plant.fail["split"] = 2
    run_id = begin(plant)
    approve(plant, run_id, "deploy")
    with plant.sessions() as db:
        assert db.scalar(select(StageExecution.attempt).where(StageExecution.run_id == run_id, StageExecution.stage_key == "split")) == 3


def test_a_stage_that_keeps_failing_asks_and_continues_where_it_stopped(plant):
    plant.fail["split"] = 3
    run_id = begin(plant)
    payload = approve(plant, run_id, "stage_failed")
    assert payload["stage"] == "split" and payload["error"] == "split went wrong"
    approve(plant, run_id, "deploy")
    assert plant.calls.count("snapshot") == 1 and plant.calls.count("split") == 4


def test_a_crash_after_deploying_does_not_deploy_twice(plant, monkeypatch):
    run_id = begin(plant)
    approve(plant, run_id, "deploy")
    set_up = plant.graph._monitoring.set_up

    class Crash(BaseException):
        """Like a killed process: nothing in the platform catches it."""

    def crash(*args):
        raise Crash
    plant.graph._monitoring.set_up = crash
    with pytest.raises(Crash):
        plant.go(run_id)
    plant.graph._monitoring.set_up = set_up
    plant.worker.advance(run_id)
    assert get_run(plant.sessions, run_id).status == "completed" and plant.server.started == 1
    with plant.sessions() as db:
        version = db.scalar(select(ModelVersion).where(ModelVersion.run_id == run_id))
        assert db.scalar(select(func.count()).select_from(AuditLog).where(
            AuditLog.action == "model.deployed", AuditLog.target == version.mlflow_model)) == 1


def test_a_cancelled_run_stops_before_the_next_stage(plant, monkeypatch):
    run_id = begin(plant)
    monkeypatch.setattr(Lab, "snapshot", lambda self, r: runs.cancel(plant.sessions, r, "amy") or {})
    assert plant.go(run_id).status == "cancelled" and plant.calls == []


# Deploying

def test_the_user_can_refuse_to_deploy(plant):
    run_id = begin(plant)
    shown = approve(plant, run_id, "deploy", yes=False)
    run = plant.go(run_id)
    assert shown["args"]["summary"] == "Good." and shown["args"]["scores"]["candidate"] == {"average_precision": 0.6}
    assert run.status == "completed" and "stored but not in use, as you decided" in run.message
    assert version_of(plant, run_id).status == "candidate" and plant.server.started == 0


def test_a_broken_model_never_replaces_a_working_one(plant):
    first = deployed(plant)
    with plant.sessions.begin() as db:
        again = db.get_one(Run, first.run_id)
        second = ModelVersion(project_id=first.project_id, mlflow_model=first.mlflow_model, version=2, trial_id=first.trial_id,
                              bundle=first.bundle, metrics={})
        db.add(second)
    plant.server.broken = True
    with pytest.raises(ConnectorError, match="The model in use was not changed"):
        plant.graph._deployment.deploy(second.id, "user:amy")
    assert version_of(plant, again.id).status == "champion" and plant.tracking.champion == 1

    # The way back, twice
    plant.server.broken = False
    plant.graph._deployment.deploy(second.id, "user:amy")
    assert plant.graph._deployment.rollback(first.mlflow_model, "user:bob").version == 1 and plant.tracking.champion == 1
    assert plant.graph._deployment.rollback(first.mlflow_model, "user:bob").version == 2
    with plant.sessions() as db:
        assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "model.rolled_back", AuditLog.actor == "user:bob")) == 2


def test_there_is_no_way_back_from_the_first_version(plant):
    with pytest.raises(ConnectorError, match="no earlier version"):
        plant.graph._deployment.rollback(deployed(plant).mlflow_model, "user:amy")


# Predictions

ROW = {"monthly_usage": 5, "plan": "basic", "signup_date": "2026-01-31"}


def test_bad_requests_are_explained(plant):
    version = deployed(plant)
    api = TestClient(create_app(plant.env, plant.graph._deployment))
    url = f"/predict/{version.mlflow_model}"
    for features, message in [({**ROW, "monthly_usage": "lots"}, "'monthly_usage' must be a number"), ({**ROW, "age": 3}, "unknown: age"),
                              ({"plan": "basic"}, "missing: monthly_usage, signup_date"), ({**ROW, "signup_date": "soon"}, "'signup_date' must be a date"),
                              ({**ROW, "plan": ["a"]}, "'plan' must be a single value"), ({**ROW, "monthly_usage": "nan"}, "must be a number")]:
        reply = api.post(url, json={"rows": [{"features": features}]})
        assert reply.status_code == 422 and message in reply.json()["detail"], reply.text
    assert api.post(url, json={"rows": []}).status_code == 422
    assert api.post("/predict/unknown", json={"rows": [{"features": ROW}]}).status_code == 404


def test_predictions_survive_trouble_around_them(plant, monkeypatch):
    version = deployed(plant)
    api = TestClient(create_app(plant.env, plant.graph._deployment))
    ask = lambda: api.post(f"/predict/{version.mlflow_model}", json={"rows": [{"entity_id": "7", "features": {**ROW, "plan": None}}]})  # noqa: E731
    assert ask().json() == {"model": version.mlflow_model, "version": 1, "predictions": [{"entity_id": "7", "value": 0.7, "label": "1"}]}
    plant.server.gone = True  # the container died: it is started again
    assert ask().status_code == 200 and plant.server.started == 2
    sent = []
    monkeypatch.setattr("backend.prediction_api.app.metric", lambda s, name, *rest: sent.append(name))
    monkeypatch.setattr("backend.prediction_api.app.PredictionLog", lambda **_: 1 / 0)  # logging fails
    assert ask().status_code == 200 and sent == ["PredictionErrors", "PredictionLatency"]
    plant.server.broken = True
    assert ask().status_code == 503
    with plant.sessions() as db:
        assert db.scalar(select(func.count()).select_from(PredictionLog).where(PredictionLog.model_version_id == version.id)) == 2


# Watching

def drifting(world, monkeypatch, version, share=0.6, scores=None):
    with world.sessions.begin() as db:
        db.add_all([PredictionLog(model_version_id=version.id, entity_id=str(i), features=ROW, prediction=0.5, latency_ms=1) for i in range(200)])
    monkeypatch.setattr(Lab, "monitor", lambda *a, **k: {"rows": 200, "columns": [], "drift_share": share, "scores": scores, "rows_with_known_outcome": 200})
    return lambda: world.worker.monitoring.check(version.id)


def test_a_problem_leads_to_one_question_not_many(plant, monkeypatch):
    version = deployed(plant)
    check = drifting(plant, monkeypatch, version)
    run_id = check()
    assert run_id is not None and check() is None
    shown = approve(plant, run_id, "start_retrain", yes=False)["args"]
    assert shown["report"]["drift"]["drift_share"] == 0.6 and shown["plan"]["stages"]
    run = plant.go(run_id)
    assert run.status == "completed" and run.message == "The model was not trained again, as you decided."
    assert check() is None  # not again for a while
    with plant.sessions.begin() as db:
        db.execute(update(Run).where(Run.id == run_id).values(ended_at=func.now() - func.make_interval(0, 0, 0, 8)))
    assert check() is not None


def test_approving_the_retrain_runs_the_same_plan_and_asks_before_replacing(plant, monkeypatch):
    version = deployed(plant)
    run_id = drifting(plant, monkeypatch, version)()
    approve(plant, run_id, "start_retrain")
    approve(plant, run_id, "deploy")
    assert plant.go(run_id).status == "completed"
    new = version_of(plant, run_id)
    assert (new.version, new.status, version_of(plant, version.run_id).status) == (2, "champion", "archived")
    names = [s["Name"] for s in platform_client("scheduler", plant.env).list_schedules(NamePrefix=plant.env.resource_prefix)["Schedules"]]
    assert names == [monitoring._schedule(plant.env, new.id)]  # the old model is no longer checked
    assert plant.worker.monitoring.check(version.id) is None


@pytest.mark.parametrize("share, now, expected", [(0.1, 0.58, False), (0.1, 0.3, True), (0.3, 0.6, False)])
def test_quality_counts_as_well_as_drift(plant, monkeypatch, share, now, expected):
    version = deployed(plant)
    assert (drifting(plant, monkeypatch, version, share, {"average_precision": now})() is not None) == expected
    with plant.sessions() as db:
        kinds = db.scalars(select(MonitorReport.kind).where(MonitorReport.model_version_id == version.id)).all()
    assert sorted(kinds) == ["drift", "performance"]


def test_schedules_and_alarms_come_back_after_the_emulator_restarts(plant):
    version = deployed(plant)
    monitoring.dismiss(plant.env, version.id)
    monitoring.dismiss(plant.env, version.id)  # safe to repeat
    with plant.sessions() as db:
        assert monitoring.arrange_all(plant.env, db) >= 1
    schedules = platform_client("scheduler", plant.env).list_schedules(NamePrefix=monitoring._schedule(plant.env, version.id))["Schedules"]
    alarms = platform_client("cloudwatch", plant.env).describe_alarms(AlarmNamePrefix=plant.env.resource_prefix)["MetricAlarms"]
    assert len(schedules) == 1 and sum(str(version.id) in a["AlarmName"] for a in alarms) == 2


def test_messages_on_the_monitor_queue(plant, monkeypatch):
    version, seen = deployed(plant), []
    monkeypatch.setattr(plant.worker.monitoring, "check", seen.append)
    alarm = '{"Message": "{\\"AlarmName\\": \\"%s\\"}"}' % monitoring._alarm(plant.env, "PredictionErrors", version.id)
    assert monitoring.read_message(alarm) == version.id
    for body in ("", "[]", "{}", '{"Message": "hello"}', '{"model_version_id": 5}', '{"model_version_id": "x"}'):
        assert monitoring.read_message(body) is None
    request_check(plant.env, version.id)
    while plant.worker.poll_monitor():
        pass
    assert len(seen) >= 1 and set(seen) == {version.id}  # a new schedule also sends its first message at once
