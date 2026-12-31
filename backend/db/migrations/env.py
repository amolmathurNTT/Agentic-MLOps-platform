from alembic import context

from backend.db.engine import platform_engine
from backend.db.models import Base
from backend.settings import get_settings


def run(connection):
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


given = context.config.attributes.get("connection")
if given is not None:
    run(given)
else:  # the alembic command line
    with platform_engine(get_settings()).begin() as connection:
        run(connection)
