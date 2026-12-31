"""questions"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(op.f('ck_run_status'), 'run', type_='check')
    op.create_check_constraint(op.f('ck_run_status'), 'run', "status IN ('queued', 'clarifying', 'discovering', 'awaiting_plan_approval', 'running', 'awaiting_approval', 'awaiting_answer', 'insufficient_data', 'failed', 'halted', 'cancelled', 'completed')")
    op.create_table('question',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('run_id', sa.Uuid(), nullable=False),
    sa.Column('agent', sa.String(), nullable=False),
    sa.Column('text', sa.String(), nullable=False),
    sa.Column('asked_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('answer', sa.String(), nullable=True),
    sa.Column('answered_by', sa.String(), nullable=True),
    sa.Column('answered_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['run_id'], ['run.id'], name=op.f('fk_question_run_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_question')),
    sa.UniqueConstraint('run_id', 'text', name=op.f('uq_question_run_id_text'))
    )
    op.add_column('run', sa.Column('message', sa.String(), nullable=True))
    op.add_column('stage_execution', sa.Column('result', postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.execute("UPDATE run SET status = 'queued' WHERE status = 'awaiting_answer'")
    op.drop_constraint(op.f('ck_run_status'), 'run', type_='check')
    op.create_check_constraint(op.f('ck_run_status'), 'run', "status IN ('queued', 'clarifying', 'discovering', 'awaiting_plan_approval', 'running', 'awaiting_approval', 'insufficient_data', 'failed', 'halted', 'cancelled', 'completed')")
    op.drop_column('stage_execution', 'result')
    op.drop_column('run', 'message')
    op.drop_table('question')
