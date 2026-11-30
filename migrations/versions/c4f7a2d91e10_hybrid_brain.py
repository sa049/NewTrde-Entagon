"""hybrid brain tables

Revision ID: c4f7a2d91e10
Revises: a83cebe54b0a
Create Date: 2026-11-29 23:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'c4f7a2d91e10'
down_revision: str | None = 'a83cebe54b0a'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'model_artifacts',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('user_id', postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column('symbol', sa.String(length=40), nullable=False),
        sa.Column('timeframe', sa.String(length=8), nullable=False),
        sa.Column('horizon', sa.Integer(), nullable=False),
        sa.Column('feature_version', sa.String(length=16), nullable=False),
        sa.Column('version', sa.String(length=32), nullable=False),
        sa.Column('path', sa.String(length=500), nullable=False),
        sa.Column('metrics', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('trained_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'ix_model_artifacts_lookup', 'model_artifacts', ['symbol', 'timeframe', 'trained_at'], unique=False
    )
    op.create_table(
        'brain_runs',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('user_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('platform_id', sa.String(length=40), nullable=False),
        sa.Column('environment', sa.String(length=16), nullable=False),
        sa.Column('symbol', sa.String(length=40), nullable=False),
        sa.Column('timeframe', sa.String(length=8), nullable=False),
        sa.Column('provider', sa.String(length=40), nullable=True),
        sa.Column('model', sa.String(length=80), nullable=True),
        sa.Column('prompt_version', sa.String(length=40), nullable=True),
        sa.Column('action', sa.String(length=8), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('ml', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('request', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('response', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('prompt_tokens', sa.Integer(), nullable=False),
        sa.Column('completion_tokens', sa.Integer(), nullable=False),
        sa.Column('cost_usd', sa.Numeric(precision=16, scale=8), nullable=False),
        sa.Column('latency_ms', sa.Integer(), nullable=False),
        sa.Column('executed', sa.Boolean(), nullable=False),
        sa.Column('order', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_brain_runs_user_created', 'brain_runs', ['user_id', 'created_at'], unique=False)
    op.create_index('ix_brain_runs_symbol_created', 'brain_runs', ['symbol', 'created_at'], unique=False)
    op.create_table(
        'order_records',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('user_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('brain_run_id', postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column('platform_id', sa.String(length=40), nullable=False),
        sa.Column('environment', sa.String(length=16), nullable=False),
        sa.Column('symbol', sa.String(length=40), nullable=False),
        sa.Column('side', sa.String(length=8), nullable=False),
        sa.Column('quantity', sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column('entry_price', sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column('sl_price', sa.Numeric(precision=24, scale=8), nullable=True),
        sa.Column('tp_price', sa.Numeric(precision=24, scale=8), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('broker_order_id', sa.String(length=80), nullable=True),
        sa.Column('position_id', postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column('request', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('response', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['brain_run_id'], ['brain_runs.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['position_id'], ['positions.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_order_records_user_created', 'order_records', ['user_id', 'created_at'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_order_records_user_created', table_name='order_records')
    op.drop_table('order_records')
    op.drop_index('ix_brain_runs_symbol_created', table_name='brain_runs')
    op.drop_index('ix_brain_runs_user_created', table_name='brain_runs')
    op.drop_table('brain_runs')
    op.drop_index('ix_model_artifacts_lookup', table_name='model_artifacts')
    op.drop_table('model_artifacts')
