"""Stores a fixed copy of a source table in S3, so a run can be repeated on the same data."""
import hashlib
import tempfile
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

from pydantic import BaseModel

from backend.aws import mirror
from backend.aws.clients import platform_client
from backend.settings import Settings

from .base import DataSource


class Snapshot(BaseModel):
    uri: str
    schema_uri: str
    sha256: str
    rows: int


def take_snapshot(settings: Settings, source: DataSource, table: str, run_id: UUID) -> Snapshot:
    """Safe to repeat: the file name comes from the content, so unchanged data gives the same file."""
    s3, bucket = platform_client("s3", settings), settings.bucket("datasets")
    schema = source.get_schema(table)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "data.csv"
        rows = source.export(table, path)
        with path.open("rb") as file:
            sha256 = hashlib.file_digest(file, "sha256").hexdigest()
        base = f"runs/{run_id}/snapshots/{quote(table, safe='')}/{sha256[:16]}"
        s3.upload_file(str(path), bucket, f"{base}.csv")
    # CSV has no column types, so they are kept next to it.
    s3.put_object(Bucket=bucket, Key=f"{base}.schema.json", Body=schema.model_dump_json().encode())
    mirror.push(settings, bucket, f"{base}.")
    return Snapshot(uri=f"s3://{bucket}/{base}.csv", schema_uri=f"s3://{bucket}/{base}.schema.json", sha256=sha256, rows=rows)
