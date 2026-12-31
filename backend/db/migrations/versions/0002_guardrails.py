"""guardrails"""
import sqlalchemy as sa
from alembic import op


revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('approval', sa.Column('requested_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False))
    op.add_column('run', sa.Column('step_limit', sa.Integer(), server_default='200', nullable=False))
    op.add_column('run', sa.Column('steps_used', sa.Integer(), server_default='0', nullable=False))


def downgrade() -> None:
    op.drop_column('run', 'steps_used')
    op.drop_column('run', 'step_limit')
    op.drop_column('approval', 'requested_at')
