"""ai model auto-detection source

Revision ID: b8d2e46c1f07
Revises: f4a71c2d9e58
Create Date: 2026-11-30 08:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b8d2e46c1f07"
down_revision: str | None = "f4a71c2d9e58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "user_settings",
        sa.Column("ai_model_source", sa.String(length=16), nullable=False, server_default="manual"),
    )


def downgrade() -> None:
    op.drop_column("user_settings", "ai_model_source")
