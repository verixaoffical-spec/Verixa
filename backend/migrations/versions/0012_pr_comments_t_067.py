"""projects.pr_comments: Verixa comments its risk analysis under each pull request, when switched on (T-067)

Revision ID: 0012
Revises: 0011
"""
import sqlalchemy as sa
from alembic import op

revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('projects', sa.Column('pr_comments', sa.Boolean(), server_default=sa.text('false'), nullable=False))


def downgrade() -> None:
    with op.batch_alter_table('projects') as batch:  # SQLite rebuilds the table to drop a column
        batch.drop_column('pr_comments')
