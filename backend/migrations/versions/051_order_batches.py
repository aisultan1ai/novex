"""Order batches: several shipments ordered and paid together.

Revision ID: 051_order_batches
Revises: 050_customer_contracts
Create Date: 2026-10-28

Why:
    «Несколько отправлений» — a customer creates 10–50 orders at once (table or
    Excel), pays them with one bank transfer / by contract. Each order stays a
    normal order_drafts row; order_batches only groups them.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "051_order_batches"
down_revision = "050_customer_contracts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "order_batches",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("mode", sa.String(length=20), nullable=False, server_default="different"),
        sa.Column("shipment_type", sa.String(length=20), nullable=False),
        sa.Column("from_city", sa.String(length=100), nullable=False),
        sa.Column("orders_count", sa.Integer(), nullable=False),
        sa.Column("total_amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="KZT"),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_order_batches_user_id", "order_batches", ["user_id"])
    op.add_column(
        "order_drafts",
        sa.Column(
            "batch_id",
            sa.Integer(),
            sa.ForeignKey("order_batches.id", ondelete="SET NULL", name="fk_order_drafts_batch_id"),
            nullable=True,
        ),
    )
    op.create_index("ix_order_drafts_batch_id", "order_drafts", ["batch_id"])


def downgrade() -> None:
    op.drop_index("ix_order_drafts_batch_id", table_name="order_drafts")
    op.drop_constraint("fk_order_drafts_batch_id", "order_drafts", type_="foreignkey")
    op.drop_column("order_drafts", "batch_id")
    op.drop_index("ix_order_batches_user_id", table_name="order_batches")
    op.drop_table("order_batches")
