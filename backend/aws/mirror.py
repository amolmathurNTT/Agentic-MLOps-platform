"""Keeps a copy of S3 objects on disk, because AWS Emulator loses everything when it stops."""
import hashlib
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote

from backend.settings import Settings

from .clients import platform_client


@dataclass(frozen=True)
class MirroredObject:
    key: str
    sha256: str


def local_path(root: Path, bucket: str, key: str) -> Path:
    """File for an S3 key. Characters that Windows forbids in file names are encoded."""
    parts = key.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"cannot mirror the S3 key {key!r}")
    return root.joinpath(bucket, *(quote(part, safe=" ") for part in parts))


def push(settings: Settings, bucket: str, prefix: str = "") -> list[MirroredObject]:
    """Copy S3 objects to disk and check them. Does nothing on real AWS, where S3 is durable."""
    if settings.aws_mode == "aws":
        return []
    s3 = platform_client("s3", settings)
    copied = []
    for key in list_keys(s3, bucket, prefix):
        path = local_path(settings.mirror_dir, bucket, key)
        body = s3.get_object(Bucket=bucket, Key=key)["Body"]
        copied.append((MirroredObject(key, _save(settings.mirror_dir, path, body)), path))
    # Checked after all writes, so two keys that share one file on Windows (A and a) are caught too.
    for item, path in copied:
        if _sha256(path) != item.sha256:
            raise OSError(f"the local copy of s3://{bucket}/{item.key} does not match")
    return [item for item, _ in copied]


def restore(settings: Settings, bucket: str) -> int:
    """Upload mirrored files that are missing from S3. Objects already in S3 are left alone."""
    settings.require_emulator("Restoring the S3 mirror")
    s3, root = platform_client("s3", settings), settings.mirror_dir / bucket
    present, restored = set(list_keys(s3, bucket)), 0
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        key = "/".join(unquote(part) for part in path.relative_to(root).parts)
        if key not in present:
            s3.upload_file(str(path), bucket, key)
            restored += 1
    return restored


def list_keys(s3, bucket: str, prefix: str = "") -> list[str]:
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
    return [item["Key"] for page in pages for item in page.get("Contents", [])]


def _save(root: Path, path: Path, body) -> str:
    """Write to a temporary file first, so a crash never leaves half a file in the mirror."""
    digest, temporary = hashlib.sha256(), root / ".tmp" / uuid.uuid4().hex
    temporary.parent.mkdir(parents=True, exist_ok=True)
    try:
        with temporary.open("wb") as file:
            for chunk in body.iter_chunks(1024 * 1024):
                digest.update(chunk)
                file.write(chunk)
        path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return digest.hexdigest()


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()
