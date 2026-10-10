"""Character appearance descriptions and recoverable portrait generation."""
from alembic import op, context
import sqlalchemy as sa

revision = '20261010_0009_portrait_generation'
down_revision = '20261010_0008_module_art'
branch_labels = None
depends_on = None


def upgrade():
    inspector = None if context.is_offline_mode() else sa.inspect(op.get_bind())
    columns = {c['name'] for c in inspector.get_columns('characters')} if inspector else set()
    if 'appearance_description' not in columns:
        op.add_column('characters', sa.Column('appearance_description', sa.Text(), nullable=True))
    if not inspector or not inspector.has_table('portrait_generations'):
        op.create_table('portrait_generations',
            sa.Column('id', sa.String(), primary_key=True),
            sa.Column('user_id', sa.String(), nullable=False),
            sa.Column('request_id', sa.String(), nullable=False),
            sa.Column('character_id', sa.String()),
            sa.Column('brief', sa.JSON(), nullable=False),
            sa.Column('prompt', sa.Text(), nullable=False),
            sa.Column('status', sa.String(24), nullable=False),
            sa.Column('asset_id', sa.String()),
            sa.Column('attempts', sa.Integer(), nullable=False),
            sa.Column('error', sa.Text()),
            sa.Column('model', sa.String(100)),
            sa.Column('elapsed_ms', sa.Integer()),
            sa.Column('created_at', sa.DateTime(), server_default=sa.func.now()),
            sa.UniqueConstraint('user_id', 'request_id', name='uq_portrait_generation_request'))
        op.create_index('ix_portrait_generations_user_id', 'portrait_generations', ['user_id'])


def downgrade():
    op.drop_table('portrait_generations')
    op.drop_column('characters', 'appearance_description')
