"""Квитанции о доставке push (Expo Push receipts).

При отправке Expo отвечает только «принято» и выдаёт номер тикета. Доставили
ли сообщение Apple и Google, видно из квитанции — она появляется в течение
~15 минут и хранится у Expo сутки. Раз в 15 минут задача:
  • берёт тикеты старше 15 минут (не больше _MAX_PER_RUN за проход);
  • запрашивает квитанции пачками до 1000;
  • DeviceNotRegistered — приложение удалено: токен удаляется;
  • InvalidCredentials / MessageTooBig / MessageRateExceeded — ERROR в лог
    (→ Sentry): без вмешательства людей push не дойдут;
  • тикеты с квитанцией удаляются; ещё не готовые проверятся в следующий раз;
  • тикеты старше суток удаляются без проверки — у Expo их уже нет.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.redis import get_redis
from app.modules.devices.push import classify_receipts, fetch_receipts, log_expo_errors
from app.modules.devices.repository import DevicesRepository, PushTicketsRepository

logger = logging.getLogger(__name__)

INTERVAL_SECS = 15 * 60
RECEIPT_DELAY = timedelta(minutes=15)
RECEIPT_TTL = timedelta(hours=24)
_MAX_PER_RUN = 10_000
_LOCK_KEY = "lock:check_push_receipts"
_LOCK_TTL = 600  # seconds — must be < job interval

_tickets = PushTicketsRepository()
_devices = DevicesRepository()


def run(db: Session) -> None:
    r = get_redis()
    if not r.set(_LOCK_KEY, "1", nx=True, ex=_LOCK_TTL):
        logger.debug("check_push_receipts: skipped — another replica holds the lock")
        return
    try:
        _run(db, datetime.now(UTC).replace(tzinfo=None))
    finally:
        r.delete(_LOCK_KEY)


def _run(db: Session, now: datetime) -> None:
    expired = _tickets.delete_sent_before(db, now - RECEIPT_TTL)
    db.commit()
    if expired:
        logger.warning("check_push_receipts: %d тикетов старше суток удалены без квитанции", expired)

    tickets = _tickets.due(db, sent_before=now - RECEIPT_DELAY, limit=_MAX_PER_RUN)
    if not tickets:
        return
    settings = get_settings()
    # Сеть/5xx — исключение: тикеты останутся и проверятся в следующий проход.
    receipts = fetch_receipts(
        list(tickets), url=settings.expo_receipts_url, access_token=settings.expo_access_token
    )
    result = classify_receipts(tickets, receipts)
    _devices.delete_tokens(db, result.dead_tokens)
    _tickets.delete(db, result.checked)
    db.commit()

    log_expo_errors(result.errors, stage="не доставил push", examples=result.examples)
    logger.info(
        "check_push_receipts: проверено %d из %d, удалено токенов %d",
        len(result.checked), len(tickets), len(result.dead_tokens),
    )
