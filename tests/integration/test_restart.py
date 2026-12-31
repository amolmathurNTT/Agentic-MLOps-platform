"""Restarts the emulator, which erases it. Run on purpose: pytest tests/integration/test_restart.py -m restart

Your own buckets are mirrored first and restored afterwards. Queued jobs and extra secrets are lost.
"""
import os
import subprocess

import pytest
from running import free_port, get_run, get_task, make_project, make_sessions, process, skip_plan, slow, wait_until, write_script

from backend.aws import mirror
from backend.aws.bootstrap import BUCKETS, DEMO_SECRET, bootstrap
from backend.aws.clients import platform_client
from backend.runtime import runs
from backend.settings import ROOT, get_settings
from demo.seed import seed


def compose(*command):
    subprocess.run(["docker-compose", "--env-file", ".env", "-f", "infra/compose.yml", *command], cwd=ROOT, check=True,
                   env={"DOCKER_HOST": "npipe:////./pipe/docker_engine", **os.environ}, capture_output=True)


def contents(settings):
    s3 = platform_client("s3", settings)
    return {(kind, key): s3.get_object(Bucket=settings.bucket(kind), Key=key)["Body"].read()
            for kind in BUCKETS for key in mirror.list_keys(s3, settings.bucket(kind))}


@pytest.mark.restart
def test_platform_recovers_from_an_emulator_restart(settings, tmp_path):
    real = get_settings()
    bootstrap(real)
    platform_client("s3", settings).put_object(Bucket=settings.bucket("datasets"), Key="run-1/data.csv", Body=b"1,2")
    # One run is in the middle of a task, and the job of another is still in the queue.
    live = settings.model_copy(update={"agent_service_url": f"http://127.0.0.1:{free_port()}", "stale_seconds": 5,
                                       "heartbeat_seconds": 1, "llm_config": tmp_path / "llm.yaml"})
    write_script(live.llm_config, slow(20))
    seed(live)
    engine, sessions = make_sessions(live)
    project = make_project(live, sessions, "restart")
    before = {}
    for each in (settings, real):
        for kind in BUCKETS:
            mirror.push(each, each.bucket(kind))
        before[each.resource_prefix] = contents(each)
    log = tmp_path / "log.txt"
    with process("backend.agent_service", live, log), process("backend.worker", live, log):
        busy = runs.start(live, sessions, project, "predict churn", "amy")
        skip_plan(sessions, busy)
        wait_until(lambda: (t := get_task(sessions, busy)) and t.status == "running", 240)
        try:
            compose("stop", "-t", "3", "mlflow", "aws-emulator")
            waiting = runs.start(live, sessions, project, "predict churn", "amy")  # its job cannot be sent
            skip_plan(sessions, waiting)
            compose("up", "-d", "--no-build", "--wait")
            assert platform_client("s3", settings).list_buckets()["Buckets"] == []
        finally:
            bootstrap(real)
        bootstrap(settings)
        try:
            wait_until(lambda: {get_run(sessions, r).status for r in (busy, waiting)} == {"completed"}, 240)
        except AssertionError:
            pytest.fail(log.read_text(errors="replace")[-3000:])
    engine.dispose()
    for each in (settings, real):
        assert contents(each) == before[each.resource_prefix]
        name = each.name(DEMO_SECRET)
        assert platform_client("secretsmanager", each).get_secret_value(SecretId=name)["SecretString"]
        platform_client("sqs", each).get_queue_url(QueueName=each.name("run-jobs"))
    print(f"\nrestored {sum(map(len, before.values()))} files")
