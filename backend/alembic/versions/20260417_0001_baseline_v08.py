"""Frozen pre-multiplayer schema for new databases.

Revision ID: 20260417_0001_baseline_v08

Previously this revision only marked pre-existing v0.8 databases. The missing
DDL is now supplied for EMPTY databases. Already stamped databases skip it.
Existing unversioned databases must be validated/adopted explicitly; never
import current ORM models here, as later revisions own subsequent columns.
"""
from alembic import context, op
import sqlalchemy as sa

revision = "20260417_0001_baseline_v08"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not context.is_offline_mode():
        existing = set(sa.inspect(op.get_bind()).get_table_names()) - {"alembic_version"}
        if existing:
            raise RuntimeError(
                "Unversioned non-empty database: back up and follow alembic/README.md "
                "before adopting an existing schema. No application tables were changed."
            )
    op.create_table('modules',
    sa.Column('id', sa.String(), nullable=False),
    sa.Column('user_id', sa.String(), nullable=True),
    sa.Column('name', sa.String(length=255), nullable=False),
    sa.Column('file_path', sa.String(length=500), nullable=False),
    sa.Column('file_type', sa.String(length=20), nullable=False),
    sa.Column('parsed_content', sa.JSON(), nullable=True),
    sa.Column('level_min', sa.Integer(), nullable=True),
    sa.Column('level_max', sa.Integer(), nullable=True),
    sa.Column('recommended_party_size', sa.Integer(), nullable=True),
    sa.Column('parse_status', sa.String(length=20), nullable=True),
    sa.Column('parse_error', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_modules_user_id'), 'modules', ['user_id'], unique=False)
    op.create_table('users',
    sa.Column('id', sa.String(), nullable=False),
    sa.Column('username', sa.String(length=50), nullable=False),
    sa.Column('password_hash', sa.String(length=200), nullable=False),
    sa.Column('display_name', sa.String(length=100), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_users_username'), 'users', ['username'], unique=True)
    op.create_table('sessions',
    sa.Column('id', sa.String(), nullable=False),
    sa.Column('user_id', sa.String(), nullable=True),
    sa.Column('module_id', sa.String(), nullable=False),
    sa.Column('player_character_id', sa.String(), nullable=True),
    sa.Column('current_scene', sa.Text(), nullable=True),
    sa.Column('session_history', sa.Text(), nullable=True),
    sa.Column('game_state', sa.JSON(), nullable=True),
    sa.Column('combat_active', sa.Boolean(), nullable=True),
    sa.Column('campaign_state', sa.JSON(), nullable=True),
    sa.Column('dify_conversation_id', sa.String(), nullable=True),
    sa.Column('save_name', sa.String(length=100), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
    sa.ForeignKeyConstraint(['module_id'], ['modules.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_sessions_user_id'), 'sessions', ['user_id'], unique=False)
    op.create_table('characters',
    sa.Column('id', sa.String(), nullable=False),
    sa.Column('session_id', sa.String(), nullable=True),
    sa.Column('is_player', sa.Boolean(), nullable=True),
    sa.Column('name', sa.String(length=100), nullable=False),
    sa.Column('race', sa.String(length=50), nullable=False),
    sa.Column('char_class', sa.String(length=50), nullable=False),
    sa.Column('subclass', sa.String(length=100), nullable=True),
    sa.Column('level', sa.Integer(), nullable=True),
    sa.Column('background', sa.String(length=100), nullable=True),
    sa.Column('alignment', sa.String(length=50), nullable=True),
    sa.Column('ability_scores', sa.JSON(), nullable=False),
    sa.Column('derived', sa.JSON(), nullable=True),
    sa.Column('hp_current', sa.Integer(), nullable=False),
    sa.Column('spell_slots', sa.JSON(), nullable=True),
    sa.Column('known_spells', sa.JSON(), nullable=True),
    sa.Column('prepared_spells', sa.JSON(), nullable=True),
    sa.Column('cantrips', sa.JSON(), nullable=True),
    sa.Column('concentration', sa.String(length=100), nullable=True),
    sa.Column('proficient_skills', sa.JSON(), nullable=True),
    sa.Column('proficient_saves', sa.JSON(), nullable=True),
    sa.Column('fighting_style', sa.String(length=50), nullable=True),
    sa.Column('languages', sa.JSON(), nullable=True),
    sa.Column('tool_proficiencies', sa.JSON(), nullable=True),
    sa.Column('feats', sa.JSON(), nullable=True),
    sa.Column('equipment', sa.JSON(), nullable=True),
    sa.Column('personality', sa.Text(), nullable=True),
    sa.Column('speech_style', sa.String(length=100), nullable=True),
    sa.Column('combat_preference', sa.String(length=100), nullable=True),
    sa.Column('backstory', sa.Text(), nullable=True),
    sa.Column('catchphrase', sa.String(length=200), nullable=True),
    sa.Column('conditions', sa.JSON(), nullable=True),
    sa.Column('condition_durations', sa.JSON(), nullable=True),
    sa.Column('death_saves', sa.JSON(), nullable=True),
    sa.Column('hit_dice_remaining', sa.Integer(), nullable=True),
    sa.Column('class_resources', sa.JSON(), nullable=True),
    sa.Column('multiclass_info', sa.JSON(), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
    sa.ForeignKeyConstraint(['session_id'], ['sessions.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('combat_states',
    sa.Column('id', sa.String(), nullable=False),
    sa.Column('session_id', sa.String(), nullable=False),
    sa.Column('grid_data', sa.JSON(), nullable=True),
    sa.Column('entity_positions', sa.JSON(), nullable=True),
    sa.Column('turn_order', sa.JSON(), nullable=True),
    sa.Column('current_turn_index', sa.Integer(), nullable=True),
    sa.Column('round_number', sa.Integer(), nullable=True),
    sa.Column('combat_log', sa.JSON(), nullable=True),
    sa.Column('turn_states', sa.JSON(), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
    sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
    sa.ForeignKeyConstraint(['session_id'], ['sessions.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('game_logs',
    sa.Column('id', sa.String(), nullable=False),
    sa.Column('session_id', sa.String(), nullable=False),
    sa.Column('role', sa.String(length=50), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('log_type', sa.String(length=20), nullable=True),
    sa.Column('dice_result', sa.JSON(), nullable=True),
    sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
    sa.ForeignKeyConstraint(['session_id'], ['sessions.id'], ),
    sa.PrimaryKeyConstraint('id')
    )


def downgrade() -> None:
    op.drop_table('game_logs')
    op.drop_table('combat_states')
    op.drop_table('characters')
    op.drop_table('sessions')
    op.drop_table('users')
    op.drop_table('modules')
