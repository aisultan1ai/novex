from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class PushDevice(Base):
    """Устройство с мобильным приложением, на которое можно слать push (задача B2).

    Одно устройство (device_id) — один токен Expo Push. Устройство принадлежит
    тому, кто последним вошёл на нём: при входе другого клиента запись
    переписывается, и чужие уведомления на телефон больше не придут.
    """

    __tablename__ = "push_devices"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    device_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    # ExponentPushToken[...] — выдаёт Expo; уникален, но может переехать на другое устройство.
    token: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    platform: Mapped[str] = mapped_column(String(10), nullable=False)
    app_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PushTicket(Base):
    """Тикет Expo Push: Expo принял сообщение, но ещё не сообщил, доставлено ли оно.

    Через 15+ минут задача workers/jobs/check_push_receipts.py запрашивает по
    тикету квитанцию. Только в ней видно, что Apple/Google отказались доставить
    push: приложение удалено (DeviceNotRegistered → токен удаляем) или сломаны
    ключи FCM/APNs (InvalidCredentials → ошибка в мониторинг). Проверенные
    тикеты удаляются; Expo хранит квитанции сутки, старше — удаляются без проверки.
    """

    __tablename__ = "push_tickets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    token: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=func.now(), nullable=False, index=True
    )
