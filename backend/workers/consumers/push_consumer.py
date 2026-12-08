"""Отправка push в мобильное приложение (см. app/modules/devices/push.py)."""

from __future__ import annotations

import logging
import socket
from threading import Event

from app.core.redis import get_redis
from app.core.request_context import bind_request_id
from app.core.streams import GROUP_PUSH, REQUEST_ID_FIELD, STREAM_PUSH

logger = logging.getLogger(__name__)

_CONSUMER_NAME = f"push-{socket.gethostname()}"


def run(stop_event: Event) -> None:
    r = get_redis()
    logger.info("Push consumer started (group=%s consumer=%s)", GROUP_PUSH, _CONSUMER_NAME)
    _recover_pending(r)

    while not stop_event.is_set():
        try:
            entries = r.xreadgroup(
                GROUP_PUSH, _CONSUMER_NAME, {STREAM_PUSH: ">"}, count=20, block=5000,
            )
        except Exception:
            logger.exception("Push consumer: xreadgroup error, retrying in 2s")
            stop_event.wait(2)
            continue
        if not entries:
            continue
        for _, messages in entries:  # type: ignore[union-attr]
            for msg_id, data in messages:
                with bind_request_id(data.get(REQUEST_ID_FIELD)):
                    try:
                        process(data)
                        r.xack(STREAM_PUSH, GROUP_PUSH, msg_id)
                    except Exception:
                        logger.exception("Push consumer: msg %s failed, left in PEL for recovery", msg_id)


def _recover_pending(r) -> None:
    """Сообщения, не подтверждённые прошлым экземпляром (упал / Expo не отвечал)."""
    entries = r.xreadgroup(GROUP_PUSH, _CONSUMER_NAME, {STREAM_PUSH: "0-0"}, count=100)
    if not entries:
        return
    for _, messages in entries:
        for msg_id, data in messages:
            with bind_request_id(data.get(REQUEST_ID_FIELD)):
                try:
                    process(data)
                except Exception:
                    logger.exception("Push consumer: pending msg %s failed, skipping", msg_id)
                finally:
                    r.xack(STREAM_PUSH, GROUP_PUSH, msg_id)


def process(data: dict) -> None:
    from datetime import UTC, datetime

    from app.core.config import get_settings
    from app.core.db import SessionLocal
    from app.modules.devices.push import build_messages, send_expo
    from app.modules.devices.repository import DevicesRepository, PushTicketsRepository
    from app.modules.notifications.models import Notification

    notification_id = int(data["notification_id"])
    repository = DevicesRepository()
    with SessionLocal() as db:
        notification = db.get(Notification, notification_id)
        if notification is None:
            return
        tokens = repository.tokens_for_user(db, notification.user_id)
        if not tokens:
            return
        messages = build_messages(
            tokens,
            notification_id=notification.id,
            type_=notification.type,
            title=notification.title,
            body=notification.body,
            link_url=notification.link_url,
        )
    settings = get_settings()
    sent = send_expo(messages, url=settings.expo_push_url, access_token=settings.expo_access_token)
    if not sent.tickets and not sent.dead_tokens:
        return
    # Push уже ушли: если запись тикетов упадёт, повторять отправку нельзя
    # (клиент получит дубль), поэтому ошибка только логируется.
    try:
        with SessionLocal() as db:
            PushTicketsRepository().add(db, sent.tickets, now=datetime.now(UTC).replace(tzinfo=None))
            repository.delete_tokens(db, sent.dead_tokens)
            db.commit()
    except Exception:
        logger.exception("Push: не удалось сохранить тикеты notification_id=%s", notification_id)
        return
    if sent.dead_tokens:
        logger.info("Push: удалено недействующих токенов: %d", len(sent.dead_tokens))
