"""The only place that creates AWS clients."""
import configparser
import os

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from backend.settings import Settings


class NoCredentials(RuntimeError):
    """AWS Emulator has not written its credentials, so it is probably not running."""


AWS_ERRORS = (BotoCoreError, ClientError, NoCredentials)  # AWS cannot be reached, or refused the call


def platform_client(service: str, settings: Settings):
    """S3, SQS, Secrets Manager, Scheduler, SNS and CloudWatch, on the emulator or on AWS.

    Do not keep emulator clients for long: its credentials and certificate change on every start.
    """
    if settings.aws_mode == "aws":
        if not settings.platform_aws_profile:
            raise RuntimeError("aws_mode is 'aws', so PLATFORM_AWS_PROFILE must be set.")
        if os.environ.get("AWS_ENDPOINT_URL"):
            raise RuntimeError("AWS_ENDPOINT_URL is set. Unset it when aws_mode is 'aws'.")
        return boto3.Session(profile_name=settings.platform_aws_profile).client(service)
    # Everything is passed explicitly, so AWS_* variables on this machine have no effect.
    path = settings.emulator_state / "emulator_credentials"
    credentials = configparser.ConfigParser()
    if not credentials.read(path) or not credentials.sections():
        raise NoCredentials(f"No emulator credentials in {path}. Is AWS Emulator running?")
    profile = credentials[credentials.sections()[0]]
    return boto3.client(
        service,
        region_name="us-east-1",
        endpoint_url=settings.emulator_endpoint,
        verify=str(settings.emulator_state / "ca.pem"),
        aws_access_key_id=profile["aws_access_key_id"],
        aws_secret_access_key=profile["aws_secret_access_key"],
        config=Config(retries={"max_attempts": 3, "mode": "standard"}, read_timeout=60),
    )


def bedrock_account(profile: str, region: str) -> tuple[str, str | None]:
    """The account behind a login, and how long Bedrock keeps prompts there. None if the login may not see that. Free."""
    session = boto3.Session(profile_name=profile, region_name=region)
    account = session.client("sts").get_caller_identity()["Account"]
    try:
        return account, session.client("bedrock").get_account_data_retention().get("mode")
    except (AttributeError, BotoCoreError, ClientError):  # not permitted, or this boto3 is too old to know it
        return account, None


def bedrock_client(profile: str, region: str):
    """Always real AWS, never AWS Emulator."""
    if os.environ.get("AWS_ENDPOINT_URL"):
        raise RuntimeError("AWS_ENDPOINT_URL is set. Unset it, so Bedrock calls cannot go to the emulator.")
    if "aws-emulator" in os.environ.get("AWS_CA_BUNDLE", ""):
        raise RuntimeError("AWS_CA_BUNDLE points at the emulator's certificate. Unset it for Bedrock.")
    return boto3.Session(profile_name=profile).client(
        "bedrock-runtime",
        region_name=region,
        endpoint_url=f"https://bedrock-runtime.{region}.amazonaws.com",
        config=Config(read_timeout=600, retries={"max_attempts": 3, "mode": "standard"}),
    )
