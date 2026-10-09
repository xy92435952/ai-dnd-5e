"""Persist character gender, portraits and private uploaded assets."""
from alembic import context, op
import sqlalchemy as sa

revision = '20261009_0007_character_art'
down_revision = '20261008_0006_room_code_index'
branch_labels = None
depends_on = None


def upgrade():
    inspector = None if context.is_offline_mode() else sa.inspect(op.get_bind())
    existing = {col['name'] for col in inspector.get_columns('characters')} if inspector else set()
    for column in (
        sa.Column('gender', sa.String(20), nullable=True),
        sa.Column('gender_label', sa.String(40), nullable=True),
        sa.Column('portrait', sa.JSON(), nullable=True),
        sa.Column('appearance_revision', sa.Integer(), nullable=False, server_default='0'),
    ):
        if column.name not in existing:
            op.add_column('characters', column)
    if not inspector or not inspector.has_table('portrait_assets'):
        op.create_table('portrait_assets',
            sa.Column('id', sa.String(), primary_key=True),
            sa.Column('user_id', sa.String(), sa.ForeignKey('users.id'), nullable=False),
            sa.Column('width', sa.Integer(), nullable=False),
            sa.Column('height', sa.Integer(), nullable=False),
            sa.Column('image', sa.LargeBinary(), nullable=False),
            sa.Column('created_at', sa.DateTime(), server_default=sa.func.now()))
        op.create_index('ix_portrait_assets_user_id', 'portrait_assets', ['user_id'])


def downgrade():
    op.drop_table('portrait_assets')
    for name in ('appearance_revision', 'portrait', 'gender_label', 'gender'):
        op.drop_column('characters', name)
