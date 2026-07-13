"""add durable session and combat revisions

Revision ID: 20260713_0005_state_revisions
Revises: 20260512_0004_game_log_table_decision
Create Date: 2026-07-13
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20260713_0005_state_revisions"
down_revision: Union[str, None] = "20260512_0004_game_log_table_decision"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("sessions") as batch:
        batch.add_column(sa.Column("session_revision", sa.Integer(), server_default="0", nullable=False))
        batch.add_column(sa.Column("combat_revision", sa.Integer(), server_default="0", nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("sessions") as batch:
        batch.drop_column("combat_revision")
        batch.drop_column("session_revision")
