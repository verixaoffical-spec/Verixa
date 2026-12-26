"""jira_boards and jira_tasks: the Jira Board, its settings and the tasks as last read (T-068)

Revision ID: 0013
Revises: 0012
"""
import sqlalchemy as sa
from alembic import op

revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'jira_boards',
        sa.Column('project_id', sa.Integer(), nullable=False),
        sa.Column('methodology', sa.String(length=10), nullable=False),
        sa.Column('statuses', sa.Text(), nullable=False),
        sa.Column('initial_status', sa.String(length=40), nullable=False),
        sa.Column('done_status', sa.String(length=40), nullable=False),
        sa.Column('auto_file', sa.Boolean(), nullable=False),
        sa.Column('auto_done', sa.Boolean(), nullable=False),
        sa.Column('sprint_field', sa.String(length=60), nullable=True),
        sa.Column('set_by', sa.Integer(), nullable=True),
        sa.Column('tried_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('synced_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('error', sa.String(length=500), nullable=True),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['set_by'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('project_id'),
    )
    op.create_table(
        'jira_tasks',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('project_id', sa.Integer(), nullable=False),
        sa.Column('key', sa.String(length=60), nullable=False),
        sa.Column('summary', sa.String(length=300), nullable=False),
        sa.Column('kind', sa.String(length=60), nullable=False),
        sa.Column('is_epic', sa.Boolean(), nullable=False),
        sa.Column('module', sa.String(length=200), nullable=True),
        sa.Column('status_id', sa.String(length=40), nullable=False),
        sa.Column('status', sa.String(length=100), nullable=False),
        sa.Column('category', sa.String(length=20), nullable=False),
        sa.Column('assignee', sa.String(length=200), nullable=True),
        sa.Column('sprint', sa.String(length=200), nullable=True),
        sa.Column('link', sa.String(length=200), nullable=True),
        sa.Column('verdict', sa.String(length=12), nullable=True),
        sa.Column('note', sa.String(length=500), nullable=True),
        sa.Column('checked_sha', sa.String(length=64), nullable=True),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('moved_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('project_id', 'key', name='uq_jira_task'),
    )


def downgrade() -> None:
    op.drop_table('jira_tasks')
    op.drop_table('jira_boards')
