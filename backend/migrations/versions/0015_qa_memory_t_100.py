"""memory_entries for QA Memory (T-100); embedding_vec vector(256) on PostgreSQL when pgvector is installed

Only adds, so the version before it keeps working on the same database.

Revision ID: 0015
Revises: 0014
"""
import sqlalchemy as sa
from alembic import op

revision = '0015'
down_revision = '0014'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'memory_entries',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('project_id', sa.Integer(), nullable=False),
        sa.Column('repo', sa.String(length=200), nullable=False),
        sa.Column('module', sa.String(length=200), nullable=True),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column('pr_number', sa.Integer(), nullable=True),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('decision', sa.String(length=40), nullable=True),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('embedding', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_memory_project_kind', 'memory_entries', ['project_id', 'kind'])
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql' and bind.execute(sa.text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")).first():
        op.execute("ALTER TABLE memory_entries ADD COLUMN embedding_vec vector(256)")


def downgrade() -> None:
    op.drop_index('ix_memory_project_kind', table_name='memory_entries')
    op.drop_table('memory_entries')
