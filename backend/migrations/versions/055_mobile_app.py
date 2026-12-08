"""Mobile app: push devices and tickets tables + users.deleted_at.

Revision ID: 055_mobile_app
Revises: 054_legal_documents
Create Date: 2026-12-08

Why:
    • push_devices — токены Expo Push устройств с приложением (задача B2).
      Одно устройство — одна запись: при входе другого клиента она
      переписывается, чтобы чужие уведомления не приходили на телефон.
    • push_tickets — тикеты Expo Push, по которым через 15+ минут
      запрашиваются квитанции о доставке (удалённые приложения, ошибки ключей).
    • users.deleted_at — удаление аккаунта клиентом из приложения
      (App Store 5.1.1(v)). Личные данные обезличиваются, заказы остаются.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "055_mobile_app"
down_revision = "054_legal_documents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "push_devices",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("device_id", sa.String(64), nullable=False),
        sa.Column("token", sa.String(255), nullable=False),
        sa.Column("platform", sa.String(10), nullable=False),
        sa.Column("app_version", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("device_id", name="uq_push_devices_device_id"),
        sa.UniqueConstraint("token", name="uq_push_devices_token"),
    )
    op.create_index("ix_push_devices_user_id", "push_devices", ["user_id"])
    op.create_table(
        "push_tickets",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("token", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_push_tickets_created_at", "push_tickets", ["created_at"])
    op.add_column("users", sa.Column("deleted_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "deleted_at")
    op.drop_index("ix_push_tickets_created_at", table_name="push_tickets")
    op.drop_table("push_tickets")
    op.drop_index("ix_push_devices_user_id", table_name="push_devices")
    op.drop_table("push_devices")
