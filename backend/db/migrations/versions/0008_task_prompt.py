"""Which prompt an agent task used."""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = depends_on = None


def upgrade() -> None:
    op.add_column("agent_task", sa.Column("prompt", sa.String()))


def downgrade() -> None:
    op.drop_column("agent_task", "prompt")
