"""Private character upgrade receipts, including unbound authoring characters."""
from alembic import op, context
import sqlalchemy as sa

revision = '20261031_0010_level_up_receipts'
down_revision = '20261010_0009_portrait_generation'
branch_labels = None
depends_on = None


def upgrade():
    inspector = None if context.is_offline_mode() else sa.inspect(op.get_bind())
    columns = {c['name'] for c in inspector.get_columns('characters')} if inspector else set()
    if 'level_up_receipts' not in columns:
        op.add_column('characters', sa.Column('level_up_receipts', sa.JSON(), nullable=True))


def downgrade():
    op.drop_column('characters', 'level_up_receipts')
