import hashlib
import json

import psycopg
import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from backend.aws import mirror
from backend.aws.bootstrap import BUCKETS, DEMO_SECRET, bootstrap, queue_arn
from backend.aws.clients import platform_client
from backend.db.engine import platform_engine
from backend.db.models import AuditLog, Base, Connector, ModelVersion, Project, Request, Run
from demo.reset import reset
from demo.seed import seed


@pytest.fixture
def db(settings):
    engine = platform_engine(settings)
    with Session(engine) as session:
        yield session
    engine.dispose()


def queue_url(sqs, settings, name):
    return sqs.get_queue_url(QueueName=settings.name(name))["QueueUrl"]


def login(settings, **secret):
    return psycopg.connect(host=secret["host"], port=secret["port"], dbname=secret["database"], user=secret["user"],
                           password=secret["password"], autocommit=True)


def test_bootstrap_can_run_again(settings, db):
    bootstrap(settings)
    assert db.scalars(select(Project.name)).all() == ["default"]
    names = {b["Name"] for b in platform_client("s3", settings).list_buckets()["Buckets"]}
    assert {settings.bucket(kind) for kind in BUCKETS} <= names


def test_migration_matches_the_models(settings):
    engine = platform_engine(settings)
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
    engine.dispose()


def test_failed_jobs_go_to_the_dead_letter_queue(settings):
    sqs = platform_client("sqs", settings)
    url, dead = queue_url(sqs, settings, "run-jobs"), queue_url(sqs, settings, "run-jobs-dlq")
    policy = json.loads(sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["RedrivePolicy"])["Attributes"]["RedrivePolicy"])
    assert policy["deadLetterTargetArn"] == queue_arn(sqs, dead) and int(policy["maxReceiveCount"]) == 3
    sqs.send_message(QueueUrl=url, MessageBody="run-1")
    for _ in range(3):  # a worker that fails three times
        message = sqs.receive_message(QueueUrl=url, WaitTimeSeconds=5)["Messages"][0]
        sqs.change_message_visibility(QueueUrl=url, ReceiptHandle=message["ReceiptHandle"], VisibilityTimeout=0)
    assert "Messages" not in sqs.receive_message(QueueUrl=url, WaitTimeSeconds=1)
    assert sqs.receive_message(QueueUrl=dead, WaitTimeSeconds=10)["Messages"][0]["Body"] == "run-1"


def test_alarm_topic_feeds_monitor_jobs(settings):
    sns, sqs = platform_client("sns", settings), platform_client("sqs", settings)
    topic = sns.create_topic(Name=settings.name("model-alarms"))["TopicArn"]
    sns.publish(TopicArn=topic, Message="drift")
    messages = sqs.receive_message(QueueUrl=queue_url(sqs, settings, "monitor-jobs"), WaitTimeSeconds=15)["Messages"]
    assert json.loads(messages[0]["Body"])["Message"] == "drift"


def test_mirror_brings_back_lost_files_and_keeps_newer_ones(settings):
    s3, bucket = platform_client("s3", settings), settings.bucket("datasets")
    files = {"run-1/data.csv": b"a,b\n1,2\n" * 500_000, "run-1/empty": b"", "run-1/odd:name é+%41.txt": b"x"}
    for key, body in files.items():
        s3.put_object(Bucket=bucket, Key=key, Body=body)
    copied = mirror.push(settings, bucket, "run-1/")
    assert {c.key: c.sha256 for c in copied} == {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}
    for key in files:
        s3.delete_object(Bucket=bucket, Key=key)
    s3.put_object(Bucket=bucket, Key="run-1/empty", Body=b"newer")
    assert bootstrap(settings)["files_restored"] == 2
    back = {k: s3.get_object(Bucket=bucket, Key=k)["Body"].read() for k in files}
    assert back == {**files, "run-1/empty": b"newer"}


def test_mirror_detects_keys_that_share_a_file(settings):
    s3, bucket = platform_client("s3", settings), settings.bucket("reports")
    s3.put_object(Bucket=bucket, Key="case/A", Body=b"1")
    s3.put_object(Bucket=bucket, Key="case/a", Body=b"2")
    root = settings.mirror_dir / "probe"
    root.mkdir()
    (root / "A").touch()
    if not (root / "a").exists():
        pytest.skip("this disk tells A and a apart")
    with pytest.raises(OSError, match="does not match"):
        mirror.push(settings, bucket, "case/")


def test_audit_log_is_append_only(db):
    db.add(AuditLog(actor="user", action="approve", target="plan", detail={}))
    db.commit()
    for change in ("UPDATE audit_log SET actor = 'x'", "DELETE FROM audit_log", "TRUNCATE audit_log"):
        with pytest.raises(DBAPIError, match="append-only"):
            db.execute(text(change))
        db.rollback()


def test_database_rejects_bad_status_and_second_champion(db):
    project = db.scalar(select(Project.id))
    db.add(Connector(project_id=project, category="data", impl="postgres", status="nonsense"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.add_all(ModelVersion(project_id=project, mlflow_model="m", version=v, status="champion", metrics={}) for v in (1, 2))
    with pytest.raises(IntegrityError):
        db.commit()


def test_connector_without_a_secret_must_be_reconnected(settings, db):
    project = db.scalar(select(Project.id))
    good, lost = (Connector(project_id=project, category="data", impl="postgres", status="connected", config_ref=name)
                  for name in (settings.name(DEMO_SECRET), settings.name("connectors/lost")))
    db.add_all([good, lost])
    db.commit()
    assert bootstrap(settings)["connectors_to_reconnect"] == 1
    db.expire_all()
    assert (good.status, lost.status) == ("connected", "needs_reconnect")


def test_demo_login_can_read_but_not_change_data(settings):
    assert seed(settings) == seed(settings) == 5000  # loading twice gives the same result
    secret = platform_client("secretsmanager", settings).get_secret_value(SecretId=settings.name(DEMO_SECRET))
    with login(settings, **json.loads(secret["SecretString"])) as reader:
        query = "SELECT count(*), count(monthly_usage), sum(churned), count(cancel_date) FROM demo.customers"
        rows, usage, churned, cancelled = reader.execute(query).fetchone()
        assert rows == 5000 and usage < rows and churned == cancelled
        for change in ("DELETE FROM demo.customers", "CREATE TABLE demo.x (a int)"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                reader.execute(change)


def test_reset_clears_runs_and_files_but_keeps_mlflow(settings, db):
    s3 = platform_client("s3", settings)
    for kind in BUCKETS:
        s3.put_object(Bucket=settings.bucket(kind), Key="keep-or-erase", Body=b"x")
        mirror.push(settings, settings.bucket(kind), "keep-or-erase")
    request = Request(project_id=db.scalar(select(Project.id)), text="predict churn", status="open")
    db.add(request)
    db.flush()
    db.add(Run(request_id=request.id, started_by="user", budget_limit=5))
    db.commit()
    db.close()
    reset(settings)
    assert db.scalar(select(func.count()).select_from(Run)) == 0
    assert db.scalars(select(Project.name)).all() == ["default"]
    left = {kind: mirror.list_keys(s3, settings.bucket(kind)) for kind in BUCKETS}
    assert left == {"datasets": [], "reports": [], "mlflow": ["keep-or-erase"]}
    assert not (settings.mirror_dir / settings.bucket("datasets")).exists()
