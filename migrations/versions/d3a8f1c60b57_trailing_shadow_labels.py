"""trailing stops, shadow bots and trade exit reasons

Revision ID: d3a8f1c60b57
Revises: d5e81b7ac340
Create Date: 2026-11-30 20:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d3a8f1c60b57"
down_revision: str | None = "d5e81b7ac340"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("bots", sa.Column("shadow", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("positions", sa.Column("initial_sl_price", sa.Numeric(24, 8), nullable=True))
    op.add_column("positions", sa.Column("atr_at_entry", sa.Numeric(24, 8), nullable=True))
    op.add_column("trades", sa.Column("exit_reason", sa.String(length=40), nullable=True))


def downgrade() -> None:
    op.drop_column("trades", "exit_reason")
    op.drop_column("positions", "atr_at_entry")
    op.drop_column("positions", "initial_sl_price")
    op.drop_column("bots", "shadow")
