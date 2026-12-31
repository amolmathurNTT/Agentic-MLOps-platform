"""initial tables"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('audit_log',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('actor', sa.String(), nullable=False),
    sa.Column('action', sa.String(), nullable=False),
    sa.Column('target', sa.String(), nullable=False),
    sa.Column('detail', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_audit_log'))
    )
    op.create_table('project',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_project')),
    sa.UniqueConstraint('name', name=op.f('uq_project_name'))
    )
    op.create_table('connector',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('project_id', sa.Uuid(), nullable=False),
    sa.Column('category', sa.String(), nullable=False),
    sa.Column('impl', sa.String(), nullable=False),
    sa.Column('config_ref', sa.String(), nullable=True),
    sa.Column('status', sa.String(), nullable=False),
    sa.Column('sampling_approved', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('probe_result', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.CheckConstraint("status IN ('connected', 'needs_reconnect', 'failed')", name=op.f('ck_connector_status')),
    sa.ForeignKeyConstraint(['project_id'], ['project.id'], name=op.f('fk_connector_project_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_connector'))
    )
    op.create_index(op.f('ix_connector_project_id'), 'connector', ['project_id'], unique=False)
    op.create_table('model_version',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('project_id', sa.Uuid(), nullable=False),
    sa.Column('mlflow_model', sa.String(), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(), server_default='candidate', nullable=False),
    sa.Column('metrics', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('approved_by', sa.String(), nullable=True),
    sa.CheckConstraint("status IN ('candidate', 'champion', 'archived')", name=op.f('ck_model_version_status')),
    sa.ForeignKeyConstraint(['project_id'], ['project.id'], name=op.f('fk_model_version_project_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_model_version')),
    sa.UniqueConstraint('mlflow_model', 'version', name=op.f('uq_model_version_mlflow_model_version'))
    )
    op.create_index(op.f('ix_model_version_project_id'), 'model_version', ['project_id'], unique=False)
    op.create_index('uq_model_version_champion', 'model_version', ['mlflow_model'], unique=True, postgresql_where=sa.text("status = 'champion'"))
    op.create_table('request',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('project_id', sa.Uuid(), nullable=False),
    sa.Column('text', sa.String(), nullable=False),
    sa.Column('status', sa.String(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['project_id'], ['project.id'], name=op.f('fk_request_project_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_request'))
    )
    op.create_index(op.f('ix_request_project_id'), 'request', ['project_id'], unique=False)
    op.create_table('ground_truth',
    sa.Column('model_version_id', sa.Uuid(), nullable=False),
    sa.Column('entity_id', sa.String(), nullable=False),
    sa.Column('actual', sa.Double(), nullable=False),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['model_version_id'], ['model_version.id'], name=op.f('fk_ground_truth_model_version_id')),
    sa.PrimaryKeyConstraint('model_version_id', 'entity_id', name=op.f('pk_ground_truth'))
    )
    op.create_table('monitor_report',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('model_version_id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('breached', sa.Boolean(), nullable=False),
    sa.Column('ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("kind IN ('drift', 'performance')", name=op.f('ck_monitor_report_kind')),
    sa.ForeignKeyConstraint(['model_version_id'], ['model_version.id'], name=op.f('fk_monitor_report_model_version_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_monitor_report'))
    )
    op.create_index(op.f('ix_monitor_report_model_version_id'), 'monitor_report', ['model_version_id'], unique=False)
    op.create_table('prediction_log',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('model_version_id', sa.Uuid(), nullable=False),
    sa.Column('entity_id', sa.String(), nullable=False),
    sa.Column('features', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('prediction', sa.Double(), nullable=False),
    sa.Column('latency_ms', sa.Double(), nullable=False),
    sa.Column('ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['model_version_id'], ['model_version.id'], name=op.f('fk_prediction_log_model_version_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_prediction_log'))
    )
    op.create_index(op.f('ix_prediction_log_model_version_id_ts'), 'prediction_log', ['model_version_id', 'ts'], unique=False)
    op.create_table('run',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('request_id', sa.Uuid(), nullable=False),
    sa.Column('started_by', sa.String(), nullable=False),
    sa.Column('parent_run_id', sa.Uuid(), nullable=True),
    sa.Column('trigger', sa.String(), server_default='user', nullable=False),
    sa.Column('status', sa.String(), server_default='queued', nullable=False),
    sa.Column('current_stage', sa.String(), nullable=True),
    sa.Column('budget_limit', sa.Numeric(precision=12, scale=6), nullable=False),
    sa.Column('budget_used', sa.Numeric(precision=12, scale=6), server_default='0', nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status IN ('queued', 'clarifying', 'discovering', 'awaiting_plan_approval', 'running', 'awaiting_approval', 'insufficient_data', 'failed', 'halted', 'cancelled', 'completed')", name=op.f('ck_run_status')),
    sa.CheckConstraint("trigger IN ('user', 'retrain')", name=op.f('ck_run_trigger')),
    sa.ForeignKeyConstraint(['parent_run_id'], ['run.id'], name=op.f('fk_run_parent_run_id')),
    sa.ForeignKeyConstraint(['request_id'], ['request.id'], name=op.f('fk_run_request_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_run'))
    )
    op.create_index(op.f('ix_run_parent_run_id'), 'run', ['parent_run_id'], unique=False)
    op.create_index(op.f('ix_run_request_id'), 'run', ['request_id'], unique=False)
    op.create_index(op.f('ix_run_status'), 'run', ['status'], unique=False)
    op.create_table('agent_event',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('run_id', sa.Uuid(), nullable=False),
    sa.Column('agent', sa.String(), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('tokens_in', sa.Integer(), server_default='0', nullable=False),
    sa.Column('tokens_out', sa.Integer(), server_default='0', nullable=False),
    sa.Column('cost', sa.Numeric(precision=12, scale=6), server_default='0', nullable=False),
    sa.Column('ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("kind IN ('thought_summary', 'tool_call', 'tool_result', 'handoff', 'error')", name=op.f('ck_agent_event_kind')),
    sa.ForeignKeyConstraint(['run_id'], ['run.id'], name=op.f('fk_agent_event_run_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_event'))
    )
    op.create_index(op.f('ix_agent_event_run_id_id'), 'agent_event', ['run_id', 'id'], unique=False)
    op.create_table('agent_task',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('run_id', sa.Uuid(), nullable=False),
    sa.Column('stage_key', sa.String(), nullable=False),
    sa.Column('agent', sa.String(), nullable=False),
    sa.Column('status', sa.String(), server_default='queued', nullable=False),
    sa.Column('input', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('result', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('heartbeat_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('attempt', sa.Integer(), server_default='0', nullable=False),
    sa.CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed')", name=op.f('ck_agent_task_status')),
    sa.ForeignKeyConstraint(['run_id'], ['run.id'], name=op.f('fk_agent_task_run_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_task'))
    )
    op.create_index(op.f('ix_agent_task_run_id'), 'agent_task', ['run_id'], unique=False)
    op.create_index(op.f('ix_agent_task_status'), 'agent_task', ['status'], unique=False)
    op.create_table('approval',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('run_id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('requested_payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('decision', sa.String(), nullable=True),
    sa.Column('decided_by', sa.String(), nullable=True),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("decision IN ('approved', 'rejected')", name=op.f('ck_approval_decision')),
    sa.ForeignKeyConstraint(['run_id'], ['run.id'], name=op.f('fk_approval_run_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_approval'))
    )
    op.create_index(op.f('ix_approval_run_id'), 'approval', ['run_id'], unique=False)
    op.create_table('artifact',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('run_id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('uri', sa.String(), nullable=False),
    sa.Column('hash', sa.String(), nullable=False),
    sa.Column('mirrored_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("kind IN ('dataset', 'model', 'report')", name=op.f('ck_artifact_kind')),
    sa.ForeignKeyConstraint(['run_id'], ['run.id'], name=op.f('fk_artifact_run_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_artifact'))
    )
    op.create_index(op.f('ix_artifact_run_id'), 'artifact', ['run_id'], unique=False)
    op.create_table('plan',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('run_id', sa.Uuid(), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('graph', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('approved_by', sa.String(), nullable=True),
    sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['run_id'], ['run.id'], name=op.f('fk_plan_run_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_plan')),
    sa.UniqueConstraint('run_id', 'version', name=op.f('uq_plan_run_id_version'))
    )
    op.create_table('stage_execution',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('run_id', sa.Uuid(), nullable=False),
    sa.Column('stage_key', sa.String(), nullable=False),
    sa.Column('owner', sa.String(), nullable=False),
    sa.Column('status', sa.String(), server_default='pending', nullable=False),
    sa.Column('attempt', sa.Integer(), server_default='0', nullable=False),
    sa.Column('input_ref', sa.String(), nullable=True),
    sa.Column('output_ref', sa.String(), nullable=True),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status IN ('pending', 'running', 'succeeded', 'failed', 'skipped')", name=op.f('ck_stage_execution_status')),
    sa.ForeignKeyConstraint(['run_id'], ['run.id'], name=op.f('fk_stage_execution_run_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_stage_execution')),
    sa.UniqueConstraint('run_id', 'stage_key', name=op.f('uq_stage_execution_run_id_stage_key'))
    )
    op.execute("""
        CREATE FUNCTION reject_audit_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'audit_log is append-only'; END $$""")
    op.execute("""
        CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_log
        FOR EACH STATEMENT EXECUTE FUNCTION reject_audit_change()""")


def downgrade() -> None:
    op.drop_table('stage_execution')
    op.drop_table('plan')
    op.drop_index(op.f('ix_artifact_run_id'), table_name='artifact')
    op.drop_table('artifact')
    op.drop_index(op.f('ix_approval_run_id'), table_name='approval')
    op.drop_table('approval')
    op.drop_index(op.f('ix_agent_task_status'), table_name='agent_task')
    op.drop_index(op.f('ix_agent_task_run_id'), table_name='agent_task')
    op.drop_table('agent_task')
    op.drop_index(op.f('ix_agent_event_run_id_id'), table_name='agent_event')
    op.drop_table('agent_event')
    op.drop_index(op.f('ix_run_status'), table_name='run')
    op.drop_index(op.f('ix_run_request_id'), table_name='run')
    op.drop_index(op.f('ix_run_parent_run_id'), table_name='run')
    op.drop_table('run')
    op.drop_index(op.f('ix_prediction_log_model_version_id_ts'), table_name='prediction_log')
    op.drop_table('prediction_log')
    op.drop_index(op.f('ix_monitor_report_model_version_id'), table_name='monitor_report')
    op.drop_table('monitor_report')
    op.drop_table('ground_truth')
    op.drop_index(op.f('ix_request_project_id'), table_name='request')
    op.drop_table('request')
    op.drop_index('uq_model_version_champion', table_name='model_version', postgresql_where=sa.text("status = 'champion'"))
    op.drop_index(op.f('ix_model_version_project_id'), table_name='model_version')
    op.drop_table('model_version')
    op.drop_index(op.f('ix_connector_project_id'), table_name='connector')
    op.drop_table('connector')
    op.drop_table('project')
    op.drop_table('audit_log')
    op.execute("DROP FUNCTION reject_audit_change()")
