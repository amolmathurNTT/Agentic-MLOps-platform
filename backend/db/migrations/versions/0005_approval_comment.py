"""approval comment"""
import sqlalchemy as sa
from alembic import op


revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('approval', sa.Column('comment', sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column('approval', 'comment')
