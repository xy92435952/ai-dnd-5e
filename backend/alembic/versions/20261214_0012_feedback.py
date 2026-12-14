"""Independent playtest reports, also supported on installs initialized with create_all."""
from alembic import context, op
import sqlalchemy as sa

revision = '20261214_0012_feedback'
down_revision = '20261209_0011_chronicle'
branch_labels = None
depends_on = None

TABLE = 'playtest_feedbacks'


def upgrade():
    inspector = None if context.is_offline_mode() else sa.inspect(op.get_bind())
    if not inspector or not inspector.has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column('id', sa.String(36), primary_key=True),
            sa.Column('user_id', sa.String(36), nullable=False),
            sa.Column('session_id', sa.String(36)),
            sa.Column('category', sa.String(40), nullable=False),
            sa.Column('comment', sa.Text(), nullable=False),
            sa.Column('target_log_id', sa.String(36)),
            sa.Column('client_context', sa.JSON(), nullable=False),
            sa.Column('server_snapshot', sa.JSON(), nullable=False),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        )
    existing = {item['name'] for item in inspector.get_indexes(TABLE)} if inspector else set()
    for column in ('user_id', 'session_id'):
        name = f'ix_{TABLE}_{column}'
        if name not in existing:
            op.create_index(name, TABLE, [column])


def downgrade():
    op.drop_table(TABLE)
