"""phase 3: execution and AI EA

Revision ID: f4a71c2d9e58
Revises: e7b3c1a95d42
Create Date: 2026-11-30 00:20:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f4a71c2d9e58"
down_revision: str | None = "e7b3c1a95d42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("brain_runs", sa.Column("prompt_hash", sa.String(length=64), nullable=True))
    op.add_column("positions", sa.Column("sl_price", sa.Numeric(precision=24, scale=8), nullable=True))
    op.add_column("positions", sa.Column("tp_price", sa.Numeric(precision=24, scale=8), nullable=True))


def downgrade() -> None:
    op.drop_column("positions", "tp_price")
    op.drop_column("positions", "sl_price")
    op.drop_column("brain_runs", "prompt_hash")
