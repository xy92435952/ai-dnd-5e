"""Alembic compatibility for the project's existing long revision identifiers."""
import sqlalchemy as sa
from alembic.ddl.postgresql import PostgresqlImpl


class ProjectPostgresqlImpl(PostgresqlImpl):
    __dialect__ = "postgresql"

    def version_table_impl(self, **kwargs):
        table = super().version_table_impl(**kwargs)
        table.c.version_num.type = sa.String(128)
        return table


def widen_version_column(connection):
    """Preserve existing stamps while allowing historical revisions >32 chars."""
    if connection.dialect.name != "postgresql":
        return
    inspector = sa.inspect(connection)
    if not inspector.has_table("alembic_version"):
        return
    column = next(c for c in inspector.get_columns("alembic_version") if c["name"] == "version_num")
    length = getattr(column["type"], "length", None)
    if length is not None and length < 128:
        connection.execute(sa.text(
            "ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(128)"
        ))
