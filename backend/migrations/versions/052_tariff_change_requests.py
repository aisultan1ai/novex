"""Tariff change requests from carriers (approved by Novex admin).

Revision ID: 052_tariff_change_requests
Revises: 051_order_batches
Create Date: 2026-10-28

Why:
    Carriers with table tariffs (Azimuth, portal carriers) propose a new
    tariff grid from their portal; the Novex admin approves (optionally with
    edits) or rejects it. Approval writes a new grid version that takes effect
    on the requested date (effective_from / effective_to on carrier_tariff_rates).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "052_tariff_change_requests"
down_revision = "051_order_batches"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tariff_change_requests",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("carrier_id", sa.Integer(), sa.ForeignKey("carriers.id"), nullable=False),
        sa.Column("service_id", sa.Integer(), sa.ForeignKey("carrier_services.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="pending"),
        sa.Column("base_rows", sa.JSON(), nullable=False),
        sa.Column("proposed_rows", sa.JSON(), nullable=False),
        sa.Column("applied_rows", sa.JSON(), nullable=True),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("applied_from", sa.Date(), nullable=True),
        sa.Column("carrier_comment", sa.Text(), nullable=True),
        sa.Column("admin_comment", sa.Text(), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("reviewed_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_tariff_change_requests_carrier_id", "tariff_change_requests", ["carrier_id"])
    op.create_index("ix_tariff_change_requests_service_id", "tariff_change_requests", ["service_id"])
    op.create_index("ix_tariff_change_requests_status", "tariff_change_requests", ["status"])
    op.create_index(
        "uq_tariff_change_requests_pending_service",
        "tariff_change_requests",
        ["service_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    op.drop_table("tariff_change_requests")
