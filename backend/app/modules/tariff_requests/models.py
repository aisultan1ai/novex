"""Заявки перевозчика на изменение тарифной сетки (одобряет админ Novex)."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, Date, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin

PENDING = "pending"
APPROVED = "approved"
APPROVED_WITH_CHANGES = "approved_with_changes"
REJECTED = "rejected"
WITHDRAWN = "withdrawn"
STATUSES = (PENDING, APPROVED, APPROVED_WITH_CHANGES, REJECTED, WITHDRAWN)


class TariffChangeRequest(Base, TimestampMixin):
    __tablename__ = "tariff_change_requests"
    __table_args__ = (
        # По одной услуге одновременно — только одна открытая заявка.
        Index(
            "uq_tariff_change_requests_pending_service",
            "service_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    carrier_id: Mapped[int] = mapped_column(ForeignKey("carriers.id"), nullable=False, index=True)
    service_id: Mapped[int] = mapped_column(
        ForeignKey("carrier_services.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(30), nullable=False, default=PENDING, index=True)
    # Строки сетки — список словарей (zone, weight_from_kg, weight_to_kg, base_price,
    # per_unit_price, per_unit_weight_kg, eta_days_min, eta_days_max).
    base_rows: Mapped[list] = mapped_column(JSON, nullable=False)       # действующая сетка при подаче
    proposed_rows: Mapped[list] = mapped_column(JSON, nullable=False)   # что предлагает перевозчик
    applied_rows: Mapped[list | None] = mapped_column(JSON, nullable=True)  # что применил админ
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    applied_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    carrier_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    admin_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    reviewed_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
