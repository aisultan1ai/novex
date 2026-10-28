"""«Несколько отправлений»: пакет заказов одного клиента, оплачиваемый одним счётом.

Каждый заказ пакета — обычный OrderDraft (трекинг, статусы, отмена, отправка
перевозчику — как у одиночного заказа); пакет только объединяет их для
оформления и оплаты. Состояние пакета не хранится, а выводится из статусов
его заказов — так оно не может разойтись с ними.

Исключение — общий забор у перевозчика (T8.8, ``carrier_pickup_*``): номер
заказа на забор, к которому привязаны накладные пакета. Такие накладные у CSE
не отменяются по одной — отмена одного заказа до забора отменяет весь пакет.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin

MODE_SAME_ADDRESS = "same_address"
MODE_DIFFERENT = "different"
BATCH_MODES = (MODE_SAME_ADDRESS, MODE_DIFFERENT)


class OrderBatch(Base, TimestampMixin):
    __tablename__ = "order_batches"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String(20), nullable=False, default=MODE_DIFFERENT)
    shipment_type: Mapped[str] = mapped_column(String(20), nullable=False)
    from_city: Mapped[str] = mapped_column(String(100), nullable=False)
    orders_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # Сумма на момент оформления (цены заказов в их снимках).
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="KZT")
    # Общий забор (pickup.py). status: active | failed | cancelled; None — не создавался.
    carrier_pickup_number: Mapped[str | None] = mapped_column(String(50), nullable=True)
    carrier_pickup_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    carrier_pickup_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    @property
    def payment_reference(self) -> str:
        """Назначение платежа для одного перевода за весь пакет."""
        return f"NOVEX-P{self.id:06d}"
