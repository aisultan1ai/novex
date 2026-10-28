"""Клиенты по договору: договор, начисления по заказам, закрытие долга пачкой.

Отдельно от payment_transactions: там статусы — PG-enum (новое значение не
откатить миграцией), а неоплаченные начисления смешались бы с проверкой чеков.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin

# Статусы — обычные строки (не PG-enum), чтобы их можно было добавлять без
# ALTER TYPE и откатывать миграцией.
CONTRACT_ACTIVE = "active"
CONTRACT_SUSPENDED = "suspended"
CONTRACT_STATUSES = (CONTRACT_ACTIVE, CONTRACT_SUSPENDED)

CHARGE_UNPAID = "unpaid"
CHARGE_PAID = "paid"
CHARGE_CANCELLED = "cancelled"          # заказ отменён до оплаты долга
CHARGE_REFUND_PENDING = "refund_pending"  # заказ отменён, а долг уже был оплачен


class CustomerContract(Base, TimestampMixin):
    """Договор клиента. Один на клиента; включает и меняет только админ."""

    __tablename__ = "customer_contracts"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    contract_number: Mapped[str] = mapped_column(String(100), nullable=False)
    contract_date: Mapped[date] = mapped_column(Date, nullable=False)
    # Пусто — бессрочный.
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Отсрочка платежа по договору (для справки в учёте), пусто — не указана.
    payment_terms_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=CONTRACT_ACTIVE)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)

    def is_usable_on(self, day: date) -> bool:
        """Можно ли оформить заказ по договору в этот день."""
        if self.status != CONTRACT_ACTIVE:
            return False
        return self.valid_until is None or self.valid_until >= day


class ContractCharge(Base, TimestampMixin):
    """Начисление по договору: заказ, оформленный «по договору». Одно на заказ."""

    __tablename__ = "contract_charges"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    contract_id: Mapped[int] = mapped_column(
        ForeignKey("customer_contracts.id"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("order_drafts.id"), nullable=False, unique=True, index=True
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="KZT")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=CHARGE_UNPAID, index=True)
    settlement_id: Mapped[int | None] = mapped_column(
        ForeignKey("contract_settlements.id"), nullable=True, index=True
    )
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ContractSettlement(Base, TimestampMixin):
    """Закрытие долга пачкой: админ отмечает оплату нескольких начислений разом."""

    __tablename__ = "contract_settlements"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    period_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="KZT")
    charges_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # Номер и дата платёжного поручения клиента.
    payment_reference: Mapped[str | None] = mapped_column(String(100), nullable=True)
    paid_on: Mapped[date] = mapped_column(Date, nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
