"""Savepoints must participate in the caller's physical database transaction.

SQLite legacy transaction control does not BEGIN for SELECT or SAVEPOINT. A
released outermost savepoint would therefore commit despite a later ORM rollback.
See https://docs.sqlalchemy.org/en/20/dialects/sqlite.html#legacy-transaction-mode-with-the-sqlite3-driver
This guard is local to nested writes; it does not change global connection modes.
"""
from contextlib import asynccontextmanager


@asynccontextmanager
async def transactional_savepoint(db):
    connection = await db.connection()
    if connection.dialect.name == 'sqlite':
        raw = await connection.get_raw_connection()
        if not raw.driver_connection.in_transaction:
            await connection.exec_driver_sql('BEGIN')
    async with db.begin_nested():
        yield
