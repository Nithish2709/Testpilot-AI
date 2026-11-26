"""0001 Initial Schema for TestPilot AI (17 Tables).

Revision ID: 0001_initial_schema
Revises: 
Create Date: 2026-11-26

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0001_initial_schema'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. users
    op.create_table(
        'users',
        sa.Column('user_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('username', sa.VARCHAR(length=100), nullable=False),
        sa.Column('email', sa.VARCHAR(length=255), nullable=False),
        sa.Column('password_hash', sa.TEXT(), nullable=False),
        sa.Column('role', sa.VARCHAR(length=20), server_default='user', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("role IN ('user', 'admin')", name='ck_users_role'),
        sa.PrimaryKeyConstraint('user_id'),
        sa.UniqueConstraint('email', name='uq_users_email')
    )

    # 2. projects
    op.create_table(
        'projects',
        sa.Column('project_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('user_id', sa.UUID(), nullable=False),
        sa.Column('project_name', sa.VARCHAR(length=150), nullable=False),
        sa.Column('description', sa.TEXT(), nullable=True),
        sa.Column('status', sa.VARCHAR(length=30), server_default='active', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('active', 'archived', 'disabled')", name='ck_projects_status'),
        sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('project_id')
    )
    op.create_index('idx_projects_user_id', 'projects', ['user_id'])

    # 3. applications
    op.create_table(
        'applications',
        sa.Column('application_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('project_id', sa.UUID(), nullable=False),
        sa.Column('application_name', sa.VARCHAR(length=150), nullable=False),
        sa.Column('application_url', sa.TEXT(), nullable=False),
        sa.Column('application_type', sa.VARCHAR(length=30), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("application_type IN ('web', 'api', 'hybrid')", name='ck_applications_type'),
        sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('application_id')
    )
    op.create_index('idx_applications_project_id', 'applications', ['project_id'])

    # 4. requirements
    op.create_table(
        'requirements',
        sa.Column('requirement_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('project_id', sa.UUID(), nullable=False),
        sa.Column('title', sa.VARCHAR(length=200), nullable=False),
        sa.Column('description', sa.TEXT(), nullable=True),
        sa.Column('expected_behaviour', sa.TEXT(), nullable=False),
        sa.Column('priority', sa.VARCHAR(length=20), server_default='medium', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("priority IN ('low', 'medium', 'high', 'critical')", name='ck_requirements_priority'),
        sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('requirement_id')
    )
    op.create_index('idx_requirements_project_id', 'requirements', ['project_id'])

    # 5. personas
    op.create_table(
        'personas',
        sa.Column('persona_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('project_id', sa.UUID(), nullable=False),
        sa.Column('persona_name', sa.VARCHAR(length=100), nullable=False),
        sa.Column('user_role', sa.VARCHAR(length=50), nullable=False),
        sa.Column('behaviour_description', sa.TEXT(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('persona_id'),
        sa.UniqueConstraint('project_id', 'persona_id', name='uq_personas_project_persona')
    )
    op.create_index('idx_personas_project_id', 'personas', ['project_id'])

    # 6. workflows
    op.create_table(
        'workflows',
        sa.Column('workflow_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('project_id', sa.UUID(), nullable=False),
        sa.Column('workflow_name', sa.VARCHAR(length=150), nullable=False),
        sa.Column('description', sa.TEXT(), nullable=True),
        sa.Column('steps', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('workflow_id'),
        sa.UniqueConstraint('project_id', 'workflow_id', name='uq_workflows_project_workflow')
    )
    op.create_index('idx_workflows_project_id', 'workflows', ['project_id'])

    # 7. requirement_workflows
    op.create_table(
        'requirement_workflows',
        sa.Column('requirement_id', sa.UUID(), nullable=False),
        sa.Column('workflow_id', sa.UUID(), nullable=False),
        sa.Column('project_id', sa.UUID(), nullable=False),
        sa.Column('assigned_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['requirement_id'], ['requirements.requirement_id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['workflow_id'], ['workflows.workflow_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('requirement_id', 'workflow_id'),
        sa.UniqueConstraint('project_id', 'requirement_id', 'workflow_id', name='uq_requirement_workflows_project_pair')
    )

    # 8. persona_workflows
    op.create_table(
        'persona_workflows',
        sa.Column('persona_id', sa.UUID(), nullable=False),
        sa.Column('workflow_id', sa.UUID(), nullable=False),
        sa.Column('project_id', sa.UUID(), nullable=False),
        sa.Column('assigned_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['persona_id'], ['personas.persona_id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['workflow_id'], ['workflows.workflow_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('persona_id', 'workflow_id'),
        sa.UniqueConstraint('project_id', 'persona_id', 'workflow_id', name='uq_persona_workflows_project_pair')
    )

    # 9. test_configurations
    op.create_table(
        'test_configurations',
        sa.Column('config_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('project_id', sa.UUID(), nullable=False),
        sa.Column('config_name', sa.VARCHAR(length=120), nullable=False),
        sa.Column('virtual_users', sa.INTEGER(), nullable=False),
        sa.Column('duration_seconds', sa.INTEGER(), nullable=False),
        sa.Column('test_type', sa.VARCHAR(length=30), nullable=False),
        sa.Column('ramp_up_seconds', sa.INTEGER(), server_default='0', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint('virtual_users BETWEEN 10 AND 500', name='ck_test_configurations_virtual_users'),
        sa.CheckConstraint('duration_seconds > 0', name='ck_test_configurations_duration_seconds'),
        sa.CheckConstraint("test_type IN ('functional', 'load', 'stress', 'spike', 'soak', 'combined')", name='ck_test_configurations_test_type'),
        sa.CheckConstraint('ramp_up_seconds >= 0', name='ck_test_configurations_ramp_up_seconds'),
        sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('config_id'),
        sa.UniqueConstraint('project_id', 'config_id', name='uq_test_configurations_project_config')
    )
    op.create_index('idx_test_configurations_project_id', 'test_configurations', ['project_id'])

    # 10. test_runs
    op.create_table(
        'test_runs',
        sa.Column('test_run_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('project_id', sa.UUID(), nullable=False),
        sa.Column('config_id', sa.UUID(), nullable=False),
        sa.Column('configuration_snapshot', sa.JSON(), nullable=False, comment='Immutable frozen configuration parameters'),
        sa.Column('status', sa.VARCHAR(length=30), server_default='queued', nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'cancelled')", name='ck_test_runs_status'),
        sa.CheckConstraint('completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at', name='ck_test_runs_completed_after_started'),
        sa.ForeignKeyConstraint(['config_id'], ['test_configurations.config_id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('test_run_id'),
        sa.UniqueConstraint('project_id', 'test_run_id', name='uq_test_runs_project_run')
    )
    op.create_index('idx_test_runs_project_created', 'test_runs', ['project_id', 'created_at'])
    op.create_index('idx_test_runs_status', 'test_runs', ['status'])

    # 11. simulation_tasks
    op.create_table(
        'simulation_tasks',
        sa.Column('task_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('test_run_id', sa.UUID(), nullable=False),
        sa.Column('persona_id', sa.UUID(), nullable=False),
        sa.Column('workflow_id', sa.UUID(), nullable=False),
        sa.Column('workflow_snapshot', sa.JSON(), nullable=False, comment='Immutable snapshot of workflow steps'),
        sa.Column('virtual_user_number', sa.INTEGER(), nullable=True),
        sa.Column('execution_engine', sa.VARCHAR(length=20), nullable=False),
        sa.Column('status', sa.VARCHAR(length=30), server_default='queued', nullable=False),
        sa.Column('scheduled_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("execution_engine IN ('locust', 'playwright', 'other')", name='ck_simulation_tasks_engine'),
        sa.CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'cancelled')", name='ck_simulation_tasks_status'),
        sa.CheckConstraint('virtual_user_number IS NULL OR virtual_user_number > 0', name='ck_simulation_tasks_vu_num'),
        sa.CheckConstraint('completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at', name='ck_simulation_tasks_completed_after_started'),
        sa.ForeignKeyConstraint(['test_run_id'], ['test_runs.test_run_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('task_id')
    )
    op.create_index('idx_simulation_tasks_test_run_status', 'simulation_tasks', ['test_run_id', 'status'])

    # 12. test_results
    op.create_table(
        'test_results',
        sa.Column('result_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('test_run_id', sa.UUID(), nullable=False),
        sa.Column('task_id', sa.UUID(), nullable=True),
        sa.Column('test_name', sa.VARCHAR(length=150), nullable=False),
        sa.Column('status', sa.VARCHAR(length=20), nullable=False),
        sa.Column('error_message', sa.TEXT(), nullable=True),
        sa.Column('expected_value', sa.JSON(), nullable=True),
        sa.Column('actual_value', sa.JSON(), nullable=True),
        sa.Column('executed_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('passed', 'failed', 'skipped', 'error')", name='ck_test_results_status'),
        sa.ForeignKeyConstraint(['task_id'], ['simulation_tasks.task_id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['test_run_id'], ['test_runs.test_run_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('result_id'),
        sa.UniqueConstraint('test_run_id', 'result_id', name='uq_test_results_run_result')
    )
    op.create_index('idx_test_results_run_executed', 'test_results', ['test_run_id', 'executed_at'])

    # 13. performance_metrics
    op.create_table(
        'performance_metrics',
        sa.Column('metric_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('test_run_id', sa.UUID(), nullable=False),
        sa.Column('metric_name', sa.VARCHAR(length=100), nullable=False),
        sa.Column('metric_value', sa.Float(), nullable=False),
        sa.Column('unit', sa.VARCHAR(length=30), nullable=False),
        sa.Column('labels', sa.JSON(), nullable=True),
        sa.Column('recorded_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['test_run_id'], ['test_runs.test_run_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('metric_id')
    )
    op.create_index('idx_performance_metrics_run_name', 'performance_metrics', ['test_run_id', 'metric_name'])

    # 14. defects
    op.create_table(
        'defects',
        sa.Column('defect_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('test_run_id', sa.UUID(), nullable=False),
        sa.Column('result_id', sa.UUID(), nullable=True),
        sa.Column('title', sa.VARCHAR(length=200), nullable=False),
        sa.Column('description', sa.TEXT(), nullable=False),
        sa.Column('severity', sa.VARCHAR(length=20), nullable=False),
        sa.Column('status', sa.VARCHAR(length=20), server_default='open', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("severity IN ('low', 'medium', 'high', 'critical')", name='ck_defects_severity'),
        sa.CheckConstraint("status IN ('open', 'triaged', 'resolved', 'closed', 'wontfix')", name='ck_defects_status'),
        sa.ForeignKeyConstraint(['result_id'], ['test_results.result_id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['test_run_id'], ['test_runs.test_run_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('defect_id')
    )
    op.create_index('idx_defects_run_status', 'defects', ['test_run_id', 'status'])

    # 15. evidence
    op.create_table(
        'evidence',
        sa.Column('evidence_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('test_run_id', sa.UUID(), nullable=False),
        sa.Column('result_id', sa.UUID(), nullable=True),
        sa.Column('defect_id', sa.UUID(), nullable=True),
        sa.Column('evidence_type', sa.VARCHAR(length=30), nullable=False),
        sa.Column('storage_path', sa.TEXT(), nullable=False),
        sa.Column('content_type', sa.VARCHAR(length=120), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("evidence_type IN ('screenshot', 'dom_snapshot', 'http_trace', 'log_excerpt', 'metrics_dump', 'other')", name='ck_evidence_type'),
        sa.ForeignKeyConstraint(['defect_id'], ['defects.defect_id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['result_id'], ['test_results.result_id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['test_run_id'], ['test_runs.test_run_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('evidence_id')
    )
    op.create_index('idx_evidence_test_run_id', 'evidence', ['test_run_id'])

    # 16. agent_executions
    op.create_table(
        'agent_executions',
        sa.Column('agent_execution_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('project_id', sa.UUID(), nullable=False),
        sa.Column('test_run_id', sa.UUID(), nullable=True),
        sa.Column('agent_name', sa.VARCHAR(length=100), nullable=False),
        sa.Column('status', sa.VARCHAR(length=30), server_default='queued', nullable=False),
        sa.Column('input_data', sa.JSON(), nullable=True),
        sa.Column('output_data', sa.JSON(), nullable=True),
        sa.Column('error_message', sa.TEXT(), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'cancelled')", name='ck_agent_executions_status'),
        sa.CheckConstraint('completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at', name='ck_agent_executions_completed_after_started'),
        sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['test_run_id'], ['test_runs.test_run_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('agent_execution_id')
    )
    op.create_index('idx_agent_executions_project_created', 'agent_executions', ['project_id', 'created_at'])

    # 17. reports
    op.create_table(
        'reports',
        sa.Column('report_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('test_run_id', sa.UUID(), nullable=False),
        sa.Column('report_type', sa.VARCHAR(length=30), nullable=False),
        sa.Column('storage_path', sa.TEXT(), nullable=False),
        sa.Column('generated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("report_type IN ('html', 'pdf', 'json', 'summary')", name='ck_reports_type'),
        sa.ForeignKeyConstraint(['test_run_id'], ['test_runs.test_run_id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('report_id')
    )
    op.create_index('idx_reports_test_run_id', 'reports', ['test_run_id'])


def downgrade() -> None:
    op.drop_table('reports')
    op.drop_table('agent_executions')
    op.drop_table('evidence')
    op.drop_table('defects')
    op.drop_table('performance_metrics')
    op.drop_table('test_results')
    op.drop_table('simulation_tasks')
    op.drop_table('test_runs')
    op.drop_table('test_configurations')
    op.drop_table('persona_workflows')
    op.drop_table('requirement_workflows')
    op.drop_table('workflows')
    op.drop_table('personas')
    op.drop_table('requirements')
    op.drop_table('applications')
    op.drop_table('projects')
    op.drop_table('users')
