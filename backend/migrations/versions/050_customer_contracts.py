"""Customer contracts: postpaid ordering for clients with a signed contract.

Revision ID: 050_customer_contracts
Revises: 049_user_locale
Create Date: 2026-10-28

Why:
    Companies with a contract may order without paying each order upfront
    («оплата по договору»). The admin enables a contract per client; every
    contract order creates an unpaid charge; the admin closes the debt in
    batches for a period. Separate tables (not payment_transactions) — that
    table uses PG enums for statuses, which cannot be rolled back cleanly.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "050_customer_contracts"
down_revision = "049_user_locale"
branch_labels = None
depends_on = None


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "customer_contracts",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("contract_number", sa.String(length=100), nullable=False),
        sa.Column("contract_date", sa.Date(), nullable=False),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column("payment_terms_days", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="active"),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("updated_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        *_timestamps(),
    )
    op.create_index("ix_customer_contracts_user_id", "customer_contracts", ["user_id"], unique=True)

    op.create_table(
        "contract_settlements",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("period_from", sa.Date(), nullable=True),
        sa.Column("period_to", sa.Date(), nullable=True),
        sa.Column("total_amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="KZT"),
        sa.Column("charges_count", sa.Integer(), nullable=False),
        sa.Column("payment_reference", sa.String(length=100), nullable=True),
        sa.Column("paid_on", sa.Date(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        *_timestamps(),
    )
    op.create_index("ix_contract_settlements_user_id", "contract_settlements", ["user_id"])

    op.create_table(
        "contract_charges",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("contract_id", sa.Integer(), sa.ForeignKey("customer_contracts.id"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("order_drafts.id"), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="KZT"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="unpaid"),
        sa.Column("settlement_id", sa.Integer(), sa.ForeignKey("contract_settlements.id"), nullable=True),
        sa.Column("paid_at", sa.DateTime(), nullable=True),
        *_timestamps(),
    )
    op.create_index("ix_contract_charges_contract_id", "contract_charges", ["contract_id"])
    op.create_index("ix_contract_charges_user_id", "contract_charges", ["user_id"])
    op.create_index("ix_contract_charges_order_id", "contract_charges", ["order_id"], unique=True)
    op.create_index("ix_contract_charges_status", "contract_charges", ["status"])
    op.create_index("ix_contract_charges_settlement_id", "contract_charges", ["settlement_id"])


def downgrade() -> None:
    op.drop_table("contract_charges")
    op.drop_table("contract_settlements")
    op.drop_table("customer_contracts")
