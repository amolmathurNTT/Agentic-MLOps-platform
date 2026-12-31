"""Trials, and what is needed to deploy and watch a model."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006"
down_revision = "0005"
branch_labels = depends_on = None

NOW = {"server_default": sa.func.now(), "nullable": False}


def upgrade() -> None:
    op.create_table(
        "trial",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("digest", sa.String(), nullable=False),
        sa.Column("algorithm", sa.String(), nullable=False),
        sa.Column("params", JSONB(), nullable=False),
        sa.Column("scores", JSONB(), nullable=False),
        sa.Column("threshold", sa.Float()),
        sa.Column("tracking_ref", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), **NOW),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_trial_run_id")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trial")),
        sa.UniqueConstraint("run_id", "name", name=op.f("uq_trial_run_id_name")),
        sa.UniqueConstraint("run_id", "digest", name=op.f("uq_trial_run_id_digest")))
    op.add_column("model_version", sa.Column("run_id", sa.Uuid()))
    op.add_column("model_version", sa.Column("trial_id", sa.Uuid()))
    op.add_column("model_version", sa.Column("bundle", JSONB(), server_default="{}", nullable=False))
    op.add_column("model_version", sa.Column("monitoring", JSONB()))
    op.add_column("model_version", sa.Column("created_at", sa.DateTime(timezone=True), **NOW))
    op.add_column("model_version", sa.Column("deployed_at", sa.DateTime(timezone=True)))
    op.create_foreign_key(op.f("fk_model_version_run_id"), "model_version", "run", ["run_id"], ["id"])
    op.create_foreign_key(op.f("fk_model_version_trial_id"), "model_version", "trial", ["trial_id"], ["id"])
    op.create_unique_constraint(op.f("uq_model_version_run_id"), "model_version", ["run_id"])


def downgrade() -> None:
    for column in ("deployed_at", "created_at", "monitoring", "bundle", "trial_id", "run_id"):
        op.drop_column("model_version", column)
    op.drop_table("trial")
