"""Character tabletop models, including installations already patched by init_db."""
from alembic import context, op
import sqlalchemy as sa

revision = '20261215_0013_miniature_assets'
down_revision = '20261214_0012_feedback'
branch_labels = None
depends_on = None

TABLE = 'miniature_assets'
INDEX = 'ix_miniature_assets_user_id'


def upgrade():
    inspector = None if context.is_offline_mode() else sa.inspect(op.get_bind())
    if not inspector or not inspector.has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column('id', sa.String(36), primary_key=True),
            sa.Column('user_id', sa.String(), sa.ForeignKey('users.id'), nullable=False),
            sa.Column('label', sa.String(80), nullable=False),
            sa.Column('byte_size', sa.Integer(), nullable=False),
            sa.Column('triangle_count', sa.Integer(), nullable=False),
            sa.Column('glb_data', sa.LargeBinary(), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
    if not inspector or INDEX not in {i['name'] for i in inspector.get_indexes(TABLE)}:
        op.create_index(INDEX, TABLE, ['user_id'])
    if not inspector or 'miniature' not in {c['name'] for c in inspector.get_columns('characters')}:
        op.add_column('characters', sa.Column('miniature', sa.JSON(), nullable=True))


def downgrade():
    op.drop_column('characters', 'miniature')
    op.drop_table(TABLE)
