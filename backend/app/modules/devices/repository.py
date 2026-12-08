from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.modules.devices.models import PushDevice, PushTicket


class DevicesRepository:
    def upsert(
        self,
        db: Session,
        *,
        user_id: int,
        device_id: str,
        token: str,
        platform: str,
        app_version: str | None,
    ) -> PushDevice:
        # Токен мог остаться за другим device_id (переустановка приложения) —
        # убираем такие записи, чтобы push не дублировались.
        db.execute(
            delete(PushDevice).where(PushDevice.token == token, PushDevice.device_id != device_id)
        )
        device = db.scalar(select(PushDevice).where(PushDevice.device_id == device_id))
        if device is None:
            device = PushDevice(device_id=device_id)
            db.add(device)
        device.user_id = user_id
        device.token = token
        device.platform = platform
        device.app_version = app_version
        db.flush()
        return device

    def delete_for_device(self, db: Session, *, user_id: int, device_id: str) -> int:
        result = db.execute(
            delete(PushDevice).where(
                PushDevice.user_id == user_id, PushDevice.device_id == device_id
            )
        )
        return int(result.rowcount or 0)  # type: ignore[attr-defined]

    def delete_for_user(self, db: Session, *, user_id: int) -> None:
        db.execute(delete(PushDevice).where(PushDevice.user_id == user_id))

    def delete_tokens(self, db: Session, tokens: Sequence[str]) -> None:
        if tokens:
            db.execute(delete(PushDevice).where(PushDevice.token.in_(list(tokens))))

    def tokens_for_user(self, db: Session, user_id: int) -> list[str]:
        return list(db.scalars(select(PushDevice.token).where(PushDevice.user_id == user_id)).all())


class PushTicketsRepository:
    def add(self, db: Session, tickets: Sequence[tuple[str, str]], *, now: datetime) -> None:
        for ticket_id, token in tickets:
            db.merge(PushTicket(id=ticket_id, token=token, created_at=now))

    def due(self, db: Session, *, sent_before: datetime, limit: int) -> dict[str, str]:
        """Самые старые тикеты, отправленные раньше sent_before: номер → токен."""
        rows = db.execute(
            select(PushTicket.id, PushTicket.token)
            .where(PushTicket.created_at <= sent_before)
            .order_by(PushTicket.created_at)
            .limit(limit)
        ).all()
        return {ticket_id: token for ticket_id, token in rows}

    def delete(self, db: Session, ticket_ids: Sequence[str]) -> None:
        if ticket_ids:
            db.execute(delete(PushTicket).where(PushTicket.id.in_(list(ticket_ids))))

    def delete_sent_before(self, db: Session, sent_before: datetime) -> int:
        result = db.execute(delete(PushTicket).where(PushTicket.created_at < sent_before))
        return int(result.rowcount or 0)  # type: ignore[attr-defined]
