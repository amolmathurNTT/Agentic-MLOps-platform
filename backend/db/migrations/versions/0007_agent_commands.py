"""Work that agents ask for and the worker does."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0007"
down_revision = "0006"
branch_labels = depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_command",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("task_attempt", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("args", JSONB(), nullable=False),
        sa.Column("digest", sa.String(), nullable=False),
        sa.Column("status", sa.String(), server_default="queued", nullable=False),
        sa.Column("attempt", sa.Integer(), server_default="0", nullable=False),
        sa.Column("result", JSONB()),
        sa.Column("error", sa.String()),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')", name=op.f("ck_agent_command_status")),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_agent_command_run_id")),
        sa.ForeignKeyConstraint(["task_id"], ["agent_task.id"], name=op.f("fk_agent_command_task_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_command")))
    op.create_index(op.f("ix_agent_command_run_id"), "agent_command", ["run_id"])
    op.create_index("uq_agent_command_open", "agent_command", ["run_id", "digest"], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'running')"))


def downgrade() -> None:
    op.drop_table("agent_command")
