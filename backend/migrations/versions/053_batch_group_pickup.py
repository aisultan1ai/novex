"""One carrier pickup for a whole batch («Несколько отправлений», T8.8).

Revision ID: 053_batch_group_pickup
Revises: 052_tariff_change_requests
Create Date: 2026-10-28

Why:
    CSE can attach all waybills of a batch to one distribution order
    (SaveDocuments IsDistribution → SaveWaybillOffice ParentOrderForWaybill),
    so a single courier collects the whole batch. Off by default per carrier
    (carriers.batch_single_pickup) until CSE confirms one courier visit.
    The batch keeps the carrier's order number and its state: cancelling one
    order of a grouped CSE batch before pickup cancels the whole batch.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "053_batch_group_pickup"
down_revision = "052_tariff_change_requests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "carriers",
        sa.Column("batch_single_pickup", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("order_batches", sa.Column("carrier_pickup_number", sa.String(50), nullable=True))
    # active | failed | cancelled; NULL — общий забор не создавался.
    op.add_column("order_batches", sa.Column("carrier_pickup_status", sa.String(20), nullable=True))
    op.add_column("order_batches", sa.Column("carrier_pickup_error", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("order_batches", "carrier_pickup_error")
    op.drop_column("order_batches", "carrier_pickup_status")
    op.drop_column("order_batches", "carrier_pickup_number")
    op.drop_column("carriers", "batch_single_pickup")
