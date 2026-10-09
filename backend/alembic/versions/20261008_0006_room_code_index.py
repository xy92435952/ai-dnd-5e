"""Align migrated room-code uniqueness with the ORM's unique index.

Both layouts enforce the same uniqueness; use one unique index consistently.
"""
from alembic import context, op
import sqlalchemy as sa

revision = "20261008_0006_room_code_index"
down_revision = "20260713_0005_state_revisions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Offline SQL describes the known previous revision. Online upgrades also
    # tolerate databases previously created by init_db() with a unique index.
    if context.is_offline_mode():
        has_constraint, has_index, unique_index = True, True, False
    else:
        inspector = sa.inspect(op.get_bind())
        has_constraint = any(c["name"] == "uq_sessions_room_code" for c in inspector.get_unique_constraints("sessions"))
        index = next((i for i in inspector.get_indexes("sessions") if i["name"] == "ix_sessions_room_code"), None)
        has_index, unique_index = index is not None, bool(index and index["unique"])
    with op.batch_alter_table("sessions") as batch:
        if has_constraint:
            batch.drop_constraint("uq_sessions_room_code", type_="unique")
        if not unique_index:
            if has_index:
                batch.drop_index("ix_sessions_room_code")
            batch.create_index("ix_sessions_room_code", ["room_code"], unique=True)


def downgrade() -> None:
    with op.batch_alter_table("sessions") as batch:
        batch.drop_index("ix_sessions_room_code")
        batch.create_unique_constraint("uq_sessions_room_code", ["room_code"])
        batch.create_index("ix_sessions_room_code", ["room_code"])
