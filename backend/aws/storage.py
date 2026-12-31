"""Files of a run in S3, with a copy on disk while we use the emulator."""
import hashlib
from pathlib import Path

from backend.settings import Settings

from . import mirror
from .clients import platform_client


def put(settings: Settings, bucket: str, key: str, path: Path) -> str:
    platform_client("s3", settings).upload_file(str(path), bucket, key)
    mirror.push(settings, bucket, key)
    return f"s3://{bucket}/{key}"


def get(settings: Settings, uri: str, path: Path) -> Path:
    bucket, key = uri.removeprefix("s3://").split("/", 1)
    s3 = platform_client("s3", settings)
    try:
        s3.download_file(bucket, key, str(path))
    except s3.exceptions.ClientError as error:
        if error.response["Error"]["Code"] != "404" or settings.aws_mode == "aws":
            raise
        mirror.restore(settings, bucket)  # the emulator was restarted
        s3.download_file(bucket, key, str(path))
    return path


def exists(settings: Settings, bucket: str, key: str) -> bool:
    return key in mirror.list_keys(platform_client("s3", settings), bucket, key)


def sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()
