"""Checks the AWS Emulator features this platform relies on. Usage: python smoke_test.py

Run it against a freshly started emulator. It only ever talks to 127.0.0.1.
"""
import configparser
import json
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
from botocore.config import Config

PORT = 9297
STATE = Path(__file__).resolve().parents[2] / ".local-state" / "aws-emulator" / str(PORT)
RUN = uuid.uuid4().hex[:8]
WAIT_SECONDS = 100


def client(service):
    # Everything is passed explicitly, so AWS_* variables on this machine have no effect.
    creds = configparser.ConfigParser()
    creds.read(STATE / "emulator_credentials")
    profile = creds[creds.sections()[0]]
    return boto3.client(
        service,
        region_name="us-east-1",
        endpoint_url=f"https://127.0.0.1:{PORT}",
        verify=str(STATE / "ca.pem"),
        aws_access_key_id=profile["aws_access_key_id"],
        aws_secret_access_key=profile["aws_secret_access_key"],
        config=Config(retries={"max_attempts": 2}, read_timeout=60),
    )


def new_queue(name):
    sqs = client("sqs")
    url = sqs.create_queue(QueueName=f"{name}-{RUN}")["QueueUrl"]
    arn = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    return sqs, url, arn


def wait_for(sqs, url, seconds=WAIT_SECONDS):
    start = time.time()
    while time.time() - start < seconds:
        messages = sqs.receive_message(QueueUrl=url, WaitTimeSeconds=5).get("Messages", [])
        if messages:
            return messages[0]["Body"], round(time.time() - start)
    raise AssertionError(f"no message within {seconds}s")


def check_account():
    identity = client("sts").get_caller_identity()
    assert identity["Account"] == "000000000000", identity
    return identity["Arn"]


def check_s3():
    s3, bucket = client("s3"), f"mlops-datasets-{RUN}"
    s3.create_bucket(Bucket=bucket)
    body = b"customer_id,churned\n1,0\n" * 1_000_000  # ~24 MB, so upload_fileobj uses multipart
    import io
    s3.upload_fileobj(io.BytesIO(body), bucket, "run/data.csv")
    assert s3.get_object(Bucket=bucket, Key="run/data.csv")["Body"].read() == body
    assert s3.list_objects_v2(Bucket=bucket, Prefix="run/")["KeyCount"] == 1
    return f"{len(body) // 2**20} MB multipart upload read back intact"


def check_secrets():
    sm, name = client("secretsmanager"), f"connectors/{RUN}"
    sm.create_secret(Name=name, SecretString=json.dumps({"password": "dummy"}))
    sm.put_secret_value(SecretId=name, SecretString=json.dumps({"password": "dummy2"}))
    assert json.loads(sm.get_secret_value(SecretId=name)["SecretString"])["password"] == "dummy2"
    return "create, update, read"


def check_sqs_dead_letter():
    sqs, dlq_url, dlq_arn = new_queue("run-jobs-dlq")
    url = sqs.create_queue(
        QueueName=f"run-jobs-{RUN}",
        Attributes={
            "VisibilityTimeout": "1",
            "RedrivePolicy": json.dumps({"deadLetterTargetArn": dlq_arn, "maxReceiveCount": 3}),
        },
    )["QueueUrl"]
    sqs.send_message(QueueUrl=url, MessageBody="run-1")
    deliveries = 0
    for _ in range(5):
        deliveries += len(sqs.receive_message(QueueUrl=url, WaitTimeSeconds=1).get("Messages", []))
        time.sleep(1.2)
    body, _ = wait_for(sqs, dlq_url, 20)
    assert body == "run-1" and deliveries == 3, deliveries
    return "3 deliveries, then dead-letter queue"


def check_schedule_to_sqs():
    sqs, url, arn = new_queue("monitor-jobs")
    iam = client("iam")
    role = iam.create_role(
        RoleName=f"scheduler-{RUN}",
        AssumeRolePolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [{
            "Effect": "Allow", "Principal": {"Service": "scheduler.amazonaws.com"}, "Action": "sts:AssumeRole"}]}),
    )["Role"]["Arn"]
    iam.put_role_policy(
        RoleName=f"scheduler-{RUN}", PolicyName="send",
        PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [{
            "Effect": "Allow", "Action": "sqs:SendMessage", "Resource": arn}]}),
    )
    when = datetime.now(timezone.utc) + timedelta(seconds=10)
    client("scheduler").create_schedule(
        Name=f"drift-{RUN}", ScheduleExpression=when.strftime("at(%Y-%m-%dT%H:%M:%S)"),
        FlexibleTimeWindow={"Mode": "OFF"},
        Target={"Arn": arn, "RoleArn": role, "Input": '{"model": "churn"}'},
    )
    body, seconds = wait_for(sqs, url)
    assert json.loads(body) == {"model": "churn"}, body
    return f"delivered after {seconds}s"


def check_alarm_to_sqs():
    sqs, url, arn = new_queue("alarm-jobs")
    sns, cw = client("sns"), client("cloudwatch")
    topic = sns.create_topic(Name=f"model-alarms-{RUN}")["TopicArn"]
    sqs.set_queue_attributes(QueueUrl=url, Attributes={"Policy": json.dumps({
        "Version": "2012-10-17", "Statement": [{
            "Effect": "Allow", "Principal": {"Service": "sns.amazonaws.com"}, "Action": "sqs:SendMessage",
            "Resource": arn, "Condition": {"ArnEquals": {"aws:SourceArn": topic}}}]})})
    sns.subscribe(TopicArn=topic, Protocol="sqs", Endpoint=arn)
    metric = {"Namespace": "AgenticMLOps", "MetricName": f"DriftShare-{RUN}"}
    cw.put_metric_alarm(
        AlarmName=f"drift-{RUN}", **metric, Statistic="Maximum", Period=10, EvaluationPeriods=1,
        Threshold=0.3, ComparisonOperator="GreaterThanThreshold", AlarmActions=[topic],
    )
    cw.put_metric_data(Namespace=metric["Namespace"], MetricData=[
        {"MetricName": metric["MetricName"], "Value": 0.9, "StorageResolution": 1}])
    body, seconds = wait_for(sqs, url)
    alarm = json.loads(json.loads(body)["Message"])
    assert alarm["NewStateValue"] == "ALARM", alarm
    return f"alarm arrived after {seconds}s"


def check_bedrock_placeholder():
    reply = client("bedrock-runtime").converse(
        modelId="us.anthropic.claude-opus-5-5",  # v1.0.1509 does not know Opus 5.6
        messages=[{"role": "user", "content": [{"text": "Reply with the word pong"}]}],
    )["output"]["message"]["content"][0]["text"]
    assert "No language model runs" in reply, reply
    return "placeholder text, as expected (real Bedrock is needed)"


CHECKS = [check_account, check_s3, check_secrets, check_sqs_dead_letter,
          check_schedule_to_sqs, check_alarm_to_sqs, check_bedrock_placeholder]


def run(check):
    try:
        return check.__name__, True, check()
    except Exception as error:  # report every check, whatever fails
        return check.__name__, False, f"{type(error).__name__}: {error}"


if __name__ == "__main__":
    with ThreadPoolExecutor(len(CHECKS)) as pool:
        results = list(pool.map(run, CHECKS))
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name[6:]:<20} {detail}")
    sys.exit(not all(ok for _, ok, _ in results))
