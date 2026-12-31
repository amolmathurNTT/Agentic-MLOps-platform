"""A platform of its own for tests and agent scenarios: database, buckets, queues. Removed afterwards."""
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg

from backend.aws.bootstrap import bootstrap
from backend.aws.clients import platform_client
from backend.aws.mirror import list_keys
from backend.sandbox.local_container import container
from backend.settings import ROOT, get_settings


@contextmanager
def isolated(folder: Path):
    run, real = uuid4().hex[:8], get_settings()
    real.require_emulator("This test")
    database = f"test_{run}"
    test = real.model_copy(update={
        "platform_db": database, "source_db": database, "resource_prefix": f"test-{run}-", "llm_config": ROOT / "tests" / "llm.yaml",
        "mirror_dir": folder / "mirror", "models_dir": folder / "models"})
    for path in (test.mirror_dir, test.models_dir):
        path.mkdir(parents=True, exist_ok=True)
    admin = dict(host=real.postgres_host, port=real.postgres_port, dbname="postgres", user="postgres",
                 password=real.postgres_password.get_secret_value(), autocommit=True)
    with psycopg.connect(**admin) as db:
        db.execute(f"CREATE DATABASE {database}")
    try:
        bootstrap(test)
        yield test
    finally:
        with psycopg.connect(**admin) as db:
            db.execute(f"DROP DATABASE {database} WITH (FORCE)")
        remove_aws_resources(test)


def remove_aws_resources(test):
    assert test.resource_prefix.startswith("test-")
    s3, sqs, sns = (platform_client(name, test) for name in ("s3", "sqs", "sns"))
    existing = {b["Name"] for b in s3.list_buckets()["Buckets"]}
    for bucket in (b for b in existing if b.startswith(test.resource_prefix)):
        for key in list_keys(s3, bucket):
            s3.delete_object(Bucket=bucket, Key=key)
        s3.delete_bucket(Bucket=bucket)
    for url in sqs.list_queues(QueueNamePrefix=test.resource_prefix).get("QueueUrls", []):
        sqs.delete_queue(QueueUrl=url)
    for topic in sns.list_topics()["Topics"]:
        if topic["TopicArn"].split(":")[-1].startswith(test.resource_prefix):
            sns.delete_topic(TopicArn=topic["TopicArn"])
    remove_models(test, s3)
    scheduler, cloudwatch, iam = (platform_client(name, test) for name in ("scheduler", "cloudwatch", "iam"))
    for schedule in scheduler.list_schedules(NamePrefix=test.resource_prefix)["Schedules"]:
        scheduler.delete_schedule(Name=schedule["Name"])
    if alarms := [a["AlarmName"] for a in cloudwatch.describe_alarms(AlarmNamePrefix=test.resource_prefix)["MetricAlarms"]]:
        cloudwatch.delete_alarms(AlarmNames=alarms)
    for role in iam.list_roles()["Roles"]:
        if role["RoleName"].startswith(test.resource_prefix):
            iam.delete_role_policy(RoleName=role["RoleName"], PolicyName="send")
            iam.delete_role(RoleName=role["RoleName"])
    secrets = platform_client("secretsmanager", test)
    for page in secrets.get_paginator("list_secrets").paginate():
        for secret in page["SecretList"]:
            if secret["Name"].startswith(test.resource_prefix):
                secrets.delete_secret(SecretId=secret["Name"], ForceDeleteWithoutRecovery=True)


def remove_models(test, s3):
    """Model servers, and what the tests stored in MLflow."""
    names = container(test, "ps", "-a", "--filter", f"name=^{test.resource_prefix}", "--format", "{{.Names}}").split()
    if names:
        container(test, "rm", "-f", "--time", "0", *names)
    api = f"{test.mlflow_url}/api/2.0/mlflow"
    mine = {"filter": f"name LIKE '{test.resource_prefix}%'", "max_results": 1000}
    for model in httpx.get(f"{api}/registered-models/search", params=mine, trust_env=False).json().get("registered_models", []):
        httpx.request("DELETE", f"{api}/registered-models/delete", json={"name": model["name"]}, trust_env=False)
    for experiment in httpx.post(f"{api}/experiments/search", json=mine, trust_env=False).json().get("experiments", []):
        for key in list_keys(s3, test.mlflow_bucket, f"{experiment['experiment_id']}/"):
            s3.delete_object(Bucket=test.mlflow_bucket, Key=key)
        httpx.post(f"{api}/experiments/delete", json={"experiment_id": experiment["experiment_id"]}, trust_env=False)
