"""Connects the demo source database and shows what it may do: python -m demo.connect"""
from sqlalchemy import select
from sqlalchemy.orm import Session

import backend.integrations  # noqa: F401
from backend.aws.bootstrap import DEMO_SECRET
from backend.db.engine import platform_engine
from backend.db.models import Connector, Project
from backend.integrations import service
from backend.settings import Settings, get_settings


def connect_demo(settings: Settings, db: Session) -> Connector:
    name = settings.name(DEMO_SECRET)
    project = db.scalar(select(Project.id).order_by(Project.created_at))
    row = db.scalar(select(Connector).where(Connector.project_id == project, Connector.category == "data_source"))
    if row is None:
        return service.connect_with_secret(settings, db, project, "postgres", name)
    if row.config_ref != name:  # it was given another login on the Connectors page
        raise SystemExit("This project uses another login. To go back to the demo data, change it on the Connectors page.")
    return service.check(settings, row)


if __name__ == "__main__":
    current = get_settings()
    with Session(platform_engine(current)) as session, session.begin():
        connector = connect_demo(current, session)
        print(f"demo source: {connector.status}")
        for check in (connector.probe_result or {}).get("checks", []):
            print(f"  {'allowed' if check['allowed'] else 'denied ':<8} {check['permission']}  {check['detail']}")
