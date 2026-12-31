"""Append-only record of what was asked, decided and done. The database rejects changes to it."""
import math
from typing import Any

from sqlalchemy.orm import Session

from backend.db.models import AuditLog


def record(db: Session, actor: str, action: str, target: str, **detail: Any) -> None:
    """`actor` is "user:<name>", "agent:<name>" or "platform". Never pass data rows or secrets."""
    db.add(AuditLog(actor=actor, action=action, target=clean(target), detail=clean(detail)))


def clean(value: Any) -> Any:
    """Make text written by an LLM safe to store: Postgres JSON rejects NUL, broken Unicode and NaN."""
    if isinstance(value, dict):
        return {clean(str(k)): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8").replace("\0", "")
    if value is None or isinstance(value, (bool, int)) or isinstance(value, float) and math.isfinite(value):
        return value
    return clean(str(value))
