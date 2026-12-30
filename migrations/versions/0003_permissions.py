"""permission requests answered on the web page"""

from alembic import op
import sqlalchemy as sa

revision = '0003_permissions'
down_revision = '0002_activity'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('permissions',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('job_id', sa.String(length=12), nullable=False),
    sa.Column('tool', sa.String(length=200), nullable=False),
    sa.Column('input', sa.JSON(), nullable=False),
    sa.Column('cwd', sa.Text(), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('all_edits', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('seen_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['job_id'], ['jobs.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_permissions_job_id'), 'permissions', ['job_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_permissions_job_id'), table_name='permissions')
    op.drop_table('permissions')
