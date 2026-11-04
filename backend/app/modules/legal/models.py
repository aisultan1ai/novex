"""Юридические страницы сайта (Условия, Политика) — текст, редактируемый из админки.

Таблица из двух строк: slug ∈ {"terms", "privacy"}. На каждый язык (ru, kk) своё
название и тело (markdown). Миграция наполняет её текущим содержимым страниц,
админка позволяет редактировать без релиза.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

LEGAL_TERMS = "terms"
LEGAL_PRIVACY = "privacy"
LEGAL_SLUGS = (LEGAL_TERMS, LEGAL_PRIVACY)


class LegalDocument(Base):
    __tablename__ = "legal_documents"

    slug: Mapped[str] = mapped_column(String(32), primary_key=True)
    title_ru: Mapped[str] = mapped_column(String(200), nullable=False)
    title_kk: Mapped[str] = mapped_column(String(200), nullable=False)
    body_ru: Mapped[str] = mapped_column(Text, nullable=False)
    body_kk: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    updated_by_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
