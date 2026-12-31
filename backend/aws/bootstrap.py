"""Prepares the platform. Run it after every emulator start: python -m backend.aws.bootstrap

It is safe to run again.
"""
import json
import ssl
import time
import urllib.request

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.engine import migrate, platform_engine
from backend.db.models import Connector, Project
from backend.settings import Settings, get_settings

from . import mirror
from .clients import platform_client
from .secrets import read_secret, save_secret

BUCKETS = ("datasets", "mlflow", "reports")
QUEUES = ("run-jobs", "sandbox-commands", "monitor-jobs")
DEMO_SECRET = "connectors/demo-source"


def bootstrap(settings: Settings) -> dict[str, int]:
    settings.require_emulator("Bootstrap")
    wait_for_emulator(settings)
    migrate(settings)
    create_buckets(settings)
    create_queues(settings)
    restored = sum(mirror.restore(settings, bucket) for bucket in {*map(settings.bucket, BUCKETS), settings.mlflow_bucket})
    save_demo_secret(settings)
    engine = platform_engine(settings)
    try:
        with Session(engine) as db, db.begin():
            if db.scalar(select(Project.id).limit(1)) is None:
                db.add(Project(name="default"))
            disconnected = mark_missing_secrets(settings, db)
            from backend.runtime.monitoring import arrange_all  # here, because that module uses this one
            watched = arrange_all(settings, db)
    finally:
        engine.dispose()
    return {"files_restored": restored, "connectors_to_reconnect": disconnected, "models_watched": watched}


def wait_for_emulator(settings: Settings, seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            # Read the certificate on each try: it is replaced while the emulator starts.
            context = ssl.create_default_context(cafile=str(settings.emulator_state / "ca.pem"))
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
            with opener.open(f"{settings.emulator_endpoint}/__admin/health", timeout=5):
                return
        except OSError as error:
            if time.monotonic() > deadline:
                raise RuntimeError(f"AWS Emulator is not ready after {seconds:.0f}s: {error}") from error
            time.sleep(1)


def create_buckets(settings: Settings) -> None:
    s3 = platform_client("s3", settings)
    existing = {bucket["Name"] for bucket in s3.list_buckets()["Buckets"]}
    for kind in BUCKETS:
        if settings.bucket(kind) not in existing:
            s3.create_bucket(Bucket=settings.bucket(kind))


def create_queues(settings: Settings) -> None:
    """Job queues with dead-letter queues, and the alarm topic that feeds monitor-jobs."""
    sqs, sns = platform_client("sqs", settings), platform_client("sns", settings)
    topic = sns.create_topic(Name=settings.name("model-alarms"))["TopicArn"]
    for queue in QUEUES:
        dead_letters = sqs.create_queue(QueueName=settings.name(f"{queue}-dlq"))["QueueUrl"]
        url = sqs.create_queue(QueueName=settings.name(queue))["QueueUrl"]
        attributes = {
            "VisibilityTimeout": "120",  # the worker extends this during long stages
            "RedrivePolicy": json.dumps({"deadLetterTargetArn": queue_arn(sqs, dead_letters), "maxReceiveCount": 3}),
        }
        if queue == "monitor-jobs":
            arn = queue_arn(sqs, url)
            attributes["Policy"] = json.dumps({"Version": "2012-10-17", "Statement": [{
                "Effect": "Allow", "Principal": {"Service": "sns.amazonaws.com"}, "Action": "sqs:SendMessage",
                "Resource": arn, "Condition": {"ArnEquals": {"aws:SourceArn": topic}}}]})
            sns.subscribe(TopicArn=topic, Protocol="sqs", Endpoint=arn)
        sqs.set_queue_attributes(QueueUrl=url, Attributes=attributes)


def scheduler_role(settings: Settings) -> str:
    """The role that lets schedules send to monitor-jobs. On real AWS it is created with the other infrastructure."""
    iam, name = platform_client("iam", settings), settings.name("mlops-scheduler")
    try:
        return iam.get_role(RoleName=name)["Role"]["Arn"]
    except iam.exceptions.NoSuchEntityException:
        settings.require_emulator("Creating the scheduler role")
    sqs = platform_client("sqs", settings)
    arn = queue_arn(sqs, sqs.get_queue_url(QueueName=settings.name("monitor-jobs"))["QueueUrl"])
    role = iam.create_role(RoleName=name, AssumeRolePolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow", "Principal": {"Service": "scheduler.amazonaws.com"}, "Action": "sts:AssumeRole"}]}))
    iam.put_role_policy(RoleName=name, PolicyName="send", PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow", "Action": "sqs:SendMessage", "Resource": arn}]}))
    return role["Role"]["Arn"]


def queue_arn(sqs, url: str) -> str:
    return sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]


def save_demo_secret(settings: Settings) -> None:
    """Read-only login for the demo source database."""
    save_secret(settings, settings.name(DEMO_SECRET), json.dumps({
        "host": settings.postgres_host, "port": settings.postgres_port, "database": settings.source_db,
        "schema": "demo", "user": "source_reader", "password": settings.source_ro_password.get_secret_value()}))


def mark_missing_secrets(settings: Settings, db: Session) -> int:
    """Secrets are never copied to disk, so other connectors must be reconnected after a restart."""
    missing = 0
    for connector in db.scalars(select(Connector).where(Connector.config_ref.is_not(None))):
        if read_secret(settings, connector.config_ref) is None:
            connector.status = "needs_reconnect"
            missing += 1
    return missing


if __name__ == "__main__":
    for step, count in bootstrap(get_settings()).items():
        print(f"{step.replace('_', ' ')}: {count}")
    print("platform ready")
