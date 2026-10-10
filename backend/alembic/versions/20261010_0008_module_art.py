"""Persistent module artwork requests and private generated images."""
from alembic import op, context
import sqlalchemy as sa

revision = '20261010_0008_module_art'
down_revision = '20261009_0007_character_art'
branch_labels = None
depends_on = None


def upgrade():
    inspector = None if context.is_offline_mode() else sa.inspect(op.get_bind())
    if not inspector or not inspector.has_table('module_art_attempts'):
        op.create_table('module_art_attempts',
            sa.Column('id', sa.String(), primary_key=True),
            sa.Column('user_id', sa.String(), nullable=False),
            sa.Column('attempted_at', sa.DateTime(), nullable=False))
        op.create_index('ix_module_art_attempts_user_id', 'module_art_attempts', ['user_id'])
    if not inspector or not inspector.has_table('module_art_jobs'):
        op.create_table('module_art_jobs',
            sa.Column('module_id', sa.String(), sa.ForeignKey('modules.id'), primary_key=True),
            sa.Column('user_id', sa.String(), nullable=False),
            sa.Column('status', sa.String(24), nullable=False),
            sa.Column('max_images', sa.Integer(), nullable=False),
            sa.Column('error', sa.Text()),
            sa.Column('created_at', sa.DateTime(), server_default=sa.func.now()))
        op.create_index('ix_module_art_jobs_user_id', 'module_art_jobs', ['user_id'])
    if not inspector or not inspector.has_table('module_art_assets'):
        op.create_table('module_art_assets',
            sa.Column('id', sa.String(), primary_key=True),
            sa.Column('module_id', sa.String(), sa.ForeignKey('modules.id'), nullable=False),
            sa.Column('user_id', sa.String(), nullable=False),
            sa.Column('kind', sa.String(16), nullable=False),
            sa.Column('target_key', sa.String(160), nullable=False),
            sa.Column('name', sa.String(255), nullable=False),
            sa.Column('source_hash', sa.String(64), nullable=False),
            sa.Column('status', sa.String(24), nullable=False),
            sa.Column('builtin_id', sa.String(100)),
            sa.Column('prompt', sa.Text(), nullable=False),
            sa.Column('error', sa.Text()),
            sa.Column('attempts', sa.Integer(), nullable=False),
            sa.Column('attempted_at', sa.DateTime()),
            sa.Column('model', sa.String(100)),
            sa.Column('elapsed_ms', sa.Integer()),
            sa.Column('width', sa.Integer()), sa.Column('height', sa.Integer()),
            sa.Column('image', sa.LargeBinary()),
            sa.Column('created_at', sa.DateTime(), server_default=sa.func.now()),
            sa.UniqueConstraint('module_id', 'kind', 'target_key', name='uq_module_art_target'))
        for column in ('module_id', 'user_id'):
            op.create_index('ix_module_art_assets_' + column, 'module_art_assets', [column])


def downgrade():
    op.drop_table('module_art_attempts')
    op.drop_table('module_art_assets')
    op.drop_table('module_art_jobs')
