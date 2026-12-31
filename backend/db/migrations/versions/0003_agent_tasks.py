"""agent tasks"""
import sqlalchemy as sa
from alembic import op


revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('agent_task', sa.Column('failures', sa.Integer(), server_default='0', nullable=False))
    op.add_column('agent_task', sa.Column('error', sa.String(), nullable=True))
    op.drop_index(op.f('ix_agent_task_run_id'), table_name='agent_task')
    op.create_unique_constraint(op.f('uq_agent_task_run_id_stage_key'), 'agent_task', ['run_id', 'stage_key'])
    op.add_column('run', sa.Column('enqueued_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('run', 'enqueued_at')
    op.drop_constraint(op.f('uq_agent_task_run_id_stage_key'), 'agent_task', type_='unique')
    op.create_index(op.f('ix_agent_task_run_id'), 'agent_task', ['run_id'], unique=False)
    op.drop_column('agent_task', 'error')
    op.drop_column('agent_task', 'failures')
