"""Run the real revision chain, independently of init_db/create_all fixtures.

CI also supplies TEST_MIGRATION_POSTGRES_URL. Each PostgreSQL test uses a
random private schema, never the configured application's database tables.
"""
import os
import uuid

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory

from adopt_database import BASELINE, adopt, migration_config
from database import Base
import models  # noqa: F401


@pytest.fixture(params=["sqlite", "postgresql"])
def migration_db(request, tmp_path):
    if request.param == "sqlite":
        engine = sa.create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
        try:
            with engine.begin() as connection:
                yield connection
        finally:
            engine.dispose()
        return
    url = os.environ.get("TEST_MIGRATION_POSTGRES_URL")
    if not url:
        pytest.skip("TEST_MIGRATION_POSTGRES_URL not configured")
    engine = sa.create_engine(url)
    schema = "migration_test_" + uuid.uuid4().hex
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        try:
            with engine.begin() as connection:
                connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
                yield connection
        finally:
            with engine.begin() as connection:
                connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        engine.dispose()


def assert_current_schema(connection):
    config = migration_config(connection)
    context = MigrationContext.configure(connection, opts={"compare_type": True})
    assert context.get_current_heads() == (ScriptDirectory.from_config(config).get_current_head(),)
    assert compare_metadata(context, Base.metadata) == []


def seed_legacy_save(connection):
    connection.execute(sa.text("INSERT INTO modules (id, name, file_path, file_type) VALUES ('module', 'Old module', '', 'md')"))
    connection.execute(sa.text("INSERT INTO sessions (id, module_id, save_name, game_state) VALUES ('save', 'module', 'Keep this save', :state)"), {"state": '{"quest": "ongoing"}'})
    connection.execute(sa.text("INSERT INTO characters (id, session_id, name, race, char_class, ability_scores, hp_current) VALUES ('hero', 'save', 'Hero', 'Human', 'Fighter', :scores, 9)"), {"scores": '{"str": 16}'})
    connection.execute(sa.text("INSERT INTO game_logs (id, session_id, role, content) VALUES ('log', 'save', 'dm', 'Keep this narrative')"))


def assert_legacy_save(connection):
    assert connection.execute(sa.text("SELECT save_name FROM sessions WHERE id='save'")).scalar_one() == "Keep this save"
    assert connection.execute(sa.text("SELECT hp_current FROM characters WHERE id='hero'")).scalar_one() == 9
    assert connection.execute(sa.text("SELECT content FROM game_logs WHERE id='log'")).scalar_one() == "Keep this narrative"
    assert connection.execute(sa.text("SELECT session_revision, combat_revision FROM sessions WHERE id='save'")).one() == (0, 0)


def test_empty_database_upgrade_matches_models_and_is_repeatable(migration_db):
    config = migration_config(migration_db)
    command.upgrade(config, "head")
    assert_current_schema(migration_db)
    command.upgrade(config, "head")
    assert_current_schema(migration_db)
    # Exercise ORM insert defaults, including timestamps, on migrated tables.
    migration_db.execute(Base.metadata.tables["modules"].insert().values(id="new", name="New", file_path="", file_type="md"))
    assert migration_db.execute(sa.text("SELECT created_at FROM modules WHERE id='new'")).scalar_one() is not None


def test_character_art_upgrade_after_runtime_compat_patch(migration_db):
    config = migration_config(migration_db)
    command.upgrade(config, '20261008_0006_room_code_index')
    seed_legacy_save(migration_db)
    migration_db.exec_driver_sql('ALTER TABLE characters ADD COLUMN gender VARCHAR(20)')
    Base.metadata.tables['portrait_assets'].create(migration_db)
    command.upgrade(config, 'head')
    assert_current_schema(migration_db)
    assert_legacy_save(migration_db)
    assert migration_db.execute(sa.text("SELECT gender, appearance_revision FROM characters WHERE id='hero'")).one() == (None, 0)


def test_feedback_upgrade_after_runtime_table_creation(migration_db):
    config = migration_config(migration_db)
    command.upgrade(config, '20261031_0010_level_up_receipts')
    seed_legacy_save(migration_db)
    migration_db.exec_driver_sql('ALTER TABLE characters ADD COLUMN chronicle_legacy JSON')
    reports = Base.metadata.tables['playtest_feedbacks']
    reports.create(migration_db)
    migration_db.execute(reports.insert().values(
        id='feedback', user_id='owner', category='praise', comment='great',
        client_context={}, server_snapshot={}))
    command.upgrade(config, 'head')
    assert_current_schema(migration_db)
    assert_legacy_save(migration_db)
    assert migration_db.scalar(sa.select(reports.c.comment)) == 'great'


def test_miniature_upgrade_after_runtime_compat_patch(migration_db):
    config = migration_config(migration_db)
    command.upgrade(config, '20261214_0012_feedback')
    seed_legacy_save(migration_db)
    migration_db.exec_driver_sql('ALTER TABLE characters ADD COLUMN miniature JSON')
    assets = Base.metadata.tables['miniature_assets']
    assets.create(migration_db)
    migration_db.execute(sa.text("INSERT INTO users (id, username, password_hash) VALUES ('u', 'test', 'unused')"))
    migration_db.execute(assets.insert().values(
        id='model', user_id='u', label='Figure', glb_data=b'xyz', byte_size=3, triangle_count=1))
    command.upgrade(config, 'head')
    assert_current_schema(migration_db)
    assert_legacy_save(migration_db)
    assert migration_db.scalar(sa.select(assets.c.glb_data)) == b'xyz'
    assert migration_db.scalar(sa.text("SELECT miniature FROM characters WHERE id='hero'")) is None


def test_stamped_baseline_preserves_existing_data(migration_db):
    config = migration_config(migration_db)
    command.upgrade(config, BASELINE)
    seed_legacy_save(migration_db)
    if migration_db.dialect.name == "postgresql":
        # Reproduce old Alembic's 32-character version table, then cross the
        # historical 37-character revision without truncation or renaming.
        migration_db.exec_driver_sql("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(32)")
    command.upgrade(config, "head")
    assert_current_schema(migration_db)
    assert_legacy_save(migration_db)


@pytest.mark.parametrize('compat_first', [False, True])
def test_private_upgrade_receipts_preserve_legacy_save(migration_db, compat_first):
    config = migration_config(migration_db)
    command.upgrade(config, '20261010_0009_portrait_generation')
    seed_legacy_save(migration_db)
    if compat_first:
        # Reproduce the nullable column added by init_db before Alembic adoption.
        migration_db.exec_driver_sql('ALTER TABLE characters ADD COLUMN level_up_receipts JSON')
    command.upgrade(config, 'head')
    assert_current_schema(migration_db)
    assert_legacy_save(migration_db)
    assert migration_db.execute(sa.text("SELECT level_up_receipts FROM characters WHERE id='hero'")).scalar_one() is None
    column = next(c for c in sa.inspect(migration_db).get_columns('characters') if c['name'] == 'level_up_receipts')
    assert column['nullable']


def test_roundtrip_to_baseline_and_upgrade_preserves_save(migration_db):
    config = migration_config(migration_db)
    command.upgrade(config, BASELINE)
    seed_legacy_save(migration_db)
    command.upgrade(config, "head")
    command.downgrade(config, BASELINE)
    command.upgrade(config, "head")
    assert_current_schema(migration_db)
    assert_legacy_save(migration_db)


@pytest.mark.parametrize("schema", ["baseline", "current"])
def test_explicit_adoption_validates_before_stamping(migration_db, schema):
    config = migration_config(migration_db)
    if schema == "baseline":
        command.upgrade(config, BASELINE)
        migration_db.exec_driver_sql("DROP TABLE alembic_version")
        seed_legacy_save(migration_db)
    else:
        Base.metadata.create_all(migration_db)
    revision = adopt(migration_db, schema=schema)
    assert not MigrationContext.configure(migration_db).get_current_heads()
    assert adopt(migration_db, schema=schema, apply=True) == revision
    command.upgrade(config, "head")
    assert_current_schema(migration_db)
    if schema == "baseline":
        assert_legacy_save(migration_db)


def test_drifted_unversioned_database_is_not_stamped(migration_db):
    Base.metadata.create_all(migration_db)
    migration_db.exec_driver_sql("ALTER TABLE game_logs DROP COLUMN visibility")
    with pytest.raises(ValueError, match="no stamp applied"):
        adopt(migration_db, schema="current", apply=True)
    assert not MigrationContext.configure(migration_db).get_current_heads()


def test_nonempty_unversioned_database_is_not_overwritten(migration_db):
    migration_db.exec_driver_sql("CREATE TABLE legacy_data (id INTEGER PRIMARY KEY)")
    migration_db.exec_driver_sql("INSERT INTO legacy_data (id) VALUES (7)")
    with pytest.raises(RuntimeError, match="Unversioned non-empty"):
        command.upgrade(migration_config(migration_db), "head")
    assert migration_db.exec_driver_sql("SELECT id FROM legacy_data").scalar_one() == 7
    assert "sessions" not in sa.inspect(migration_db).get_table_names()


def test_primary_key_drift_is_not_stamped(migration_db):
    metadata = sa.MetaData()
    for table in Base.metadata.sorted_tables:
        table.to_metadata(metadata)
    table = metadata.tables["game_logs"]
    table.constraints.remove(table.primary_key)
    table.c.id.primary_key = False
    table.append_constraint(sa.PrimaryKeyConstraint())
    metadata.create_all(migration_db)
    with pytest.raises(ValueError, match="primary_key"):
        adopt(migration_db, schema="current", apply=True)
    assert not MigrationContext.configure(migration_db).get_current_heads()
