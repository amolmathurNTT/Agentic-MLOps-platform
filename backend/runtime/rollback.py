"""Goes back to the version that was in use before: python -m backend.runtime.rollback <model>"""
import getpass
import sys

from sqlalchemy.orm import sessionmaker

from backend.db.engine import platform_engine
from backend.db.models import ModelVersion
from backend.settings import get_settings

from .deployment import Deployment
from .lab import Lab
from .monitoring import Monitoring


def go_back(deployment: Deployment, monitoring: Monitoring, model: str, user: str) -> ModelVersion:
    """The earlier version answers from now on, and is watched the way it was before."""
    version = deployment.rollback(model, user)
    if version.monitoring:
        monitoring.set_up(version.id, version.monitoring)
    return version


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    settings = get_settings()
    sessions = sessionmaker(platform_engine(settings), expire_on_commit=False)
    lab = Lab(settings, sessions)
    version = go_back(Deployment(settings, sessions, lab), Monitoring(settings, sessions, lab), sys.argv[1], f"user:{getpass.getuser()}")
    print(f"version {version.version} of {version.mlflow_model} is in use again")
