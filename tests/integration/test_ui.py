"""The built UI in a real browser, against the whole platform: separate processes, and the agent service in its container. Takes a few minutes.

Needs Node, Chrome or Edge, and in the folder frontend: npm install, npm run build.
"""
import json
import os
import subprocess
from contextlib import ExitStack

import httpx
import pytest
from agent_container import agent_container, build
from agent_container import logs as agent_logs
from running import free_port, make_sessions, process, wait_until
from sqlalchemy import delete, select

from backend.aws.bootstrap import DEMO_SECRET
from backend.aws.clients import platform_client
from backend.db.models import Connector, ModelVersion, Project, Run
from backend.settings import ROOT

FRONTEND = ROOT / "frontend"


def answers(url):
    try:
        return httpx.get(url, trust_env=False, timeout=5).status_code == 200
    except httpx.HTTPError:
        return False


def test_a_user_gets_from_data_to_a_watched_model(base, tmp_path):
    if not (FRONTEND / "dist" / "index.html").exists():
        pytest.fail("The UI is not built. In the folder frontend, run: npm install, then npm run build")
    settings = base.model_copy(update={name: f"http://127.0.0.1:{free_port()}" for name in ("api_url", "prediction_api_url")})
    build()
    engine, sessions = make_sessions(settings)
    with sessions.begin() as db:  # as after the bootstrap: a project without data
        db.execute(delete(Connector))
        project = db.scalars(select(Project)).one()
        project.name = f"{settings.resource_prefix}{project.name}"  # it names the model in MLflow, which the tests share with the demo
    login = platform_client("secretsmanager", settings).get_secret_value(SecretId=settings.name(DEMO_SECRET))["SecretString"]
    pictures = os.environ.get("UI_PICTURES", str(tmp_path / "pictures"))
    logs = {name: tmp_path / f"{name}.log" for name in ("api", "worker", "prediction_api")}
    with ExitStack() as running:
        agents = running.enter_context(agent_container(settings, tmp_path))
        for name, log in logs.items():
            running.enter_context(process(f"backend.{name}", settings, log))
        for address in (f"{settings.api_url}/api/projects", f"{settings.agent_service_url}/ping", f"{settings.prediction_api_url}/health"):
            wait_until(lambda: answers(address), 90)
        wait_until(lambda: all(s["ok"] for s in httpx.get(f"{settings.api_url}/api/platform/services", trust_env=False, timeout=20).json()), 90)
        journey = subprocess.run(["node", "e2e/journey.mjs", settings.api_url, pictures], cwd=FRONTEND, env={**os.environ, "LOGIN": login},
                                 capture_output=True, text=True, encoding="utf-8", timeout=560)
        said = agent_logs(settings, agents)
    print(journey.stdout)
    trouble = "\n".join(f"--- {name}\n{log.read_text(encoding='utf-8', errors='replace')[-1500:]}" for name, log in logs.items()) + f"\n--- agent_service\n{said}"
    assert journey.returncode == 0, f"{journey.stdout[-3000:]}\n{journey.stderr[-1500:]}\n{trouble}"
    assert json.loads(login)["password"] not in trouble
    with sessions() as db:
        assert [(v.version, v.status) for v in db.scalars(select(ModelVersion))] == [(1, "champion")]
        assert sorted((r.trigger, r.status) for r in db.scalars(select(Run))) == [
            ("retrain", "completed"), ("user", "cancelled"), ("user", "completed")]
    engine.dispose()
