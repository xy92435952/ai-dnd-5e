"""Bring Alembic-only installs up to the pre-P2 runtime schema."""
from alembic import context, op
import sqlalchemy as sa

revision = '20261209_0011_chronicle'
down_revision = '20261031_0010_level_up_receipts'
branch_labels = None
depends_on = None


def upgrade():
    if not context.is_offline_mode():
        columns = sa.inspect(op.get_bind()).get_columns('characters')
        if any(column['name'] == 'chronicle_legacy' for column in columns):
            return
    op.add_column('characters', sa.Column('chronicle_legacy', sa.JSON(), nullable=True))


def downgrade():
    # init_db may have added this column long before the database was stamped.
    # Retain existing commemorations across application rollbacks.
    pass
