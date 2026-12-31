"""Connecting, checking and opening connectors. Logins live in Secrets Manager, never in the database."""
import json
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.aws.secrets import read_secret, save_secret
from backend.db.models import Connector as ConnectorRow
from backend.guardrails import approvals
from backend.settings import Settings

from . import registry
from .base import Connector, ConnectorError, DataSource


def connect(settings: Settings, db: Session, project_id: UUID, impl: str, config: dict) -> ConnectorRow:
    """Save a new connector and check what it may do. The caller commits."""
    registry.get(impl).Config.model_validate(config)
    connector_id = uuid4()
    name = settings.name(f"connectors/{connector_id}")
    save_secret(settings, name, json.dumps(config))
    return connect_with_secret(settings, db, project_id, impl, name, connector_id)


def connect_with_secret(settings: Settings, db: Session, project_id: UUID, impl: str, secret_name: str,
                        connector_id: UUID | None = None) -> ConnectorRow:
    """The same, for a login that is already in Secrets Manager."""
    row = ConnectorRow(id=connector_id or uuid4(), project_id=project_id, category=registry.get(impl).category,
                       impl=impl, config_ref=secret_name, status="failed", sampling_approved=False)
    db.add(row)
    return check(settings, row)


def reconnect(settings: Settings, db: Session, row: ConnectorRow, config: dict) -> ConnectorRow:
    """Replace the login. It may now point at other data, so approval to read sample rows is withdrawn."""
    registry.get(row.impl).Config.model_validate(config)
    row.sampling_approved = False
    approvals.withdraw_sampling(db, row.id)
    row.config_ref = settings.name(f"connectors/{row.id}")  # its own, never one that is shared, such as the demo login
    save_secret(settings, row.config_ref, json.dumps(config))
    return check(settings, row)


def check(settings: Settings, row: ConnectorRow) -> ConnectorRow:
    """Run the permission probe again and record the result."""
    try:
        connector = _build(settings, row)
    except ConnectorError:
        row.status, row.probe_result = "needs_reconnect", None
        return row
    result = connector.probe()
    row.probe_result = result.model_dump()
    row.status = "connected" if result.allows(connector.required_permissions) else "failed"
    return row


def open_connector(settings: Settings, row: ConnectorRow) -> Connector:
    if row.status != "connected":
        raise ConnectorError(f"The {row.impl} connector is not ready (status: {row.status}). Check it on the Connectors page.")
    return _build(settings, row)


def find_data_source(db: Session, project_id: UUID) -> ConnectorRow:
    """The project's connected data source. Only reads Postgres. v1 supports one per project."""
    rows = db.scalars(select(ConnectorRow).where(
        ConnectorRow.project_id == project_id, ConnectorRow.category == "data_source", ConnectorRow.status == "connected")).all()
    if len(rows) != 1:
        raise ConnectorError("Connect a data source first." if not rows else "Only one connected data source is supported.")
    return rows[0]


def open_data_source(settings: Settings, db: Session, project_id: UUID) -> DataSource:
    return open_connector(settings, find_data_source(db, project_id))


def _build(settings: Settings, row: ConnectorRow) -> Connector:
    value = read_secret(settings, row.config_ref)
    if value is None:
        raise ConnectorError(f"The login for the {row.impl} connector is missing. Connect it again.")
    implementation = registry.get(row.impl)
    return implementation(implementation.Config.model_validate_json(value), sampling_approved=row.sampling_approved)
