"""Validate an unversioned schema before explicitly stamping it into Alembic."""
from __future__ import annotations

import argparse
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory

from config import settings
from database import Base
import models  # noqa: F401


BACKEND_DIR = Path(__file__).resolve().parent
BASELINE = "20260417_0001_baseline_v08"


def migration_config(connection=None):
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def baseline_metadata():
    """Build the frozen historical schema in an isolated scratch database."""
    engine = sa.create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as connection:
            command.upgrade(migration_config(connection), BASELINE)
            metadata = sa.MetaData()
            metadata.reflect(connection, only=lambda name, _: name != "alembic_version")
            # Compare portable SQLAlchemy types, not SQLite's DATETIME/VARCHAR.
            for table in metadata.tables.values():
                for column in table.columns:
                    column.type = column.type.as_generic()
            return metadata
    finally:
        engine.dispose()


def adopt(connection, *, schema: str, apply: bool = False) -> str:
    context = MigrationContext.configure(connection, opts={"compare_type": True})
    if context.get_current_heads():
        raise ValueError("Database is already versioned; use alembic current/upgrade instead.")
    if schema not in {"current", "baseline"}:
        raise ValueError("Choose current or baseline explicitly.")
    metadata = Base.metadata if schema == "current" else baseline_metadata()
    differences = compare_metadata(context, metadata)
    # Alembic autogenerate does not detect primary-key changes reliably.
    inspector = sa.inspect(connection)
    existing_tables = set(inspector.get_table_names())
    for table in metadata.tables.values():
        if table.name in existing_tables:
            actual = inspector.get_pk_constraint(table.name)["constrained_columns"]
            expected = [column.name for column in table.primary_key.columns]
            if actual != expected:
                differences.append(("primary_key", table.name, actual, expected))
    if differences:
        # Schema objects only; never dump rows or credentials into diagnostics.
        raise ValueError(f"Schema differs from {schema}; no stamp applied: {differences!r}")
    config = migration_config(connection)
    revision = ScriptDirectory.from_config(config).get_current_head() if schema == "current" else BASELINE
    if apply:
        command.stamp(config, revision)
    return revision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", choices=["current", "baseline"], required=True)
    parser.add_argument("--apply", action="store_true", help="Stamp only after a successful schema comparison.")
    args = parser.parse_args()
    url = sa.engine.make_url(settings.database_url)
    drivers = {"sqlite+aiosqlite": "sqlite", "postgresql+asyncpg": "postgresql+psycopg"}
    url = url.set(drivername=drivers.get(url.drivername, url.drivername))
    engine = sa.create_engine(url)
    try:
        with engine.begin() as connection:
            revision = adopt(connection, schema=args.schema, apply=args.apply)
        print(f"{'Stamped' if args.apply else 'Validated (no changes)'}: {revision}")
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
