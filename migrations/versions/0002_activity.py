"""what a job is doing right now"""

from alembic import op
import sqlalchemy as sa

revision = '0002_activity'
down_revision = 'fca57b617827'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('jobs', sa.Column('activity', sa.String(length=200), nullable=True))
    op.add_column('jobs', sa.Column('activity_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('jobs', 'activity_at')
    op.drop_column('jobs', 'activity')
