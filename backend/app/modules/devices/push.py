"""Push-уведомления в мобильное приложение (задача B2).

Как устроено:
  1. Любое уведомление в кабинете создаётся через
     NotificationsRepository.create — это единая точка. Она вызывает
     queue_push(db, notification_id): id запоминается в сессии БД.
  2. После коммита транзакции (event after_commit) id публикуются в Redis
     Stream novex:push. Откат транзакции — список очищается: клиент не получит
     push о смене статуса, которая не сохранилась.
  3. Воркер (workers/consumers/push_consumer.py) читает поток, берёт
     уведомление и токены устройств владельца и шлёт их в Expo Push Service.
     Токены, которые Expo сразу вернул как DeviceNotRegistered (приложение
     удалено), удаляются; номера принятых сообщений (тикеты) сохраняются.
  4. Ответ Expo при отправке значит только «принято». Доставили ли push Apple
     и Google, видно из квитанций: их раз в 15 минут забирает задача
     workers/jobs/check_push_receipts.py — удаляет токены удалённых приложений
     и пишет в лог ошибки (сломанные ключи FCM/APNs, слишком большое сообщение,
     превышен лимит), чтобы их было видно в мониторинге.

В push уходят только заголовок и текст уведомления — те же, что клиент видит
в кабинете — плюс order_id для перехода на экран заказа.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import event
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_PENDING_KEY = "novex_push_pending"
# Expo принимает до 100 сообщений и до 1000 квитанций за запрос.
_EXPO_BATCH = 100
EXPO_RECEIPTS_BATCH = 1000
# Ошибки, при которых push не дойдёт ни до кого, пока их не исправят люди:
# ключи FCM/APNs, размер сообщения, лимит Expo. Пишутся как ERROR (→ Sentry).
ALERT_ERRORS = frozenset({"InvalidCredentials", "MessageTooBig", "MessageRateExceeded"})
_ORDER_LINK = re.compile(r"^/(?:[a-z]{2}/)?dashboard/orders/(\d+)(?:[/?#]|$)")


def queue_push(db: Session, notification_id: int) -> None:
    info = getattr(db, "info", None)
    if not isinstance(info, dict):  # тестовые моки сессии
        return
    info.setdefault(_PENDING_KEY, []).append(int(notification_id))


@event.listens_for(Session, "after_commit")
def _publish_after_commit(session: Session) -> None:
    pending = session.info.pop(_PENDING_KEY, None)
    if not pending:
        return
    from app.core.streams import STREAM_PUSH, publish

    for notification_id in pending:
        try:
            publish(STREAM_PUSH, {"notification_id": str(notification_id)})
        except Exception:
            # Push — дополнение к уведомлению в кабинете, а не замена: сбой
            # Redis не должен ломать запрос, который уже закоммитил данные.
            logger.warning("Push: не удалось поставить в очередь notification_id=%s",
                           notification_id, exc_info=True)


@event.listens_for(Session, "after_rollback")
def _drop_after_rollback(session: Session) -> None:
    session.info.pop(_PENDING_KEY, None)


def order_id_from_link(link_url: str | None) -> int | None:
    if not link_url:
        return None
    match = _ORDER_LINK.match(link_url)
    return int(match.group(1)) if match else None


def build_messages(
    tokens: list[str],
    *,
    notification_id: int,
    type_: str,
    title: str,
    body: str | None,
    link_url: str | None,
) -> list[dict[str, Any]]:
    data: dict[str, Any] = {"notification_id": notification_id, "type": type_}
    order_id = order_id_from_link(link_url)
    if order_id is not None:
        data["order_id"] = order_id
    if link_url:
        data["link_url"] = link_url
    message: dict[str, Any] = {
        "title": title,
        "sound": "default",
        "channelId": "default",
        "priority": "high",
        "data": data,
    }
    if body:
        message["body"] = body
    return [{**message, "to": token} for token in tokens]


@dataclass
class SendResult:
    # (номер тикета, токен) — по ним позже запрашиваются квитанции.
    tickets: list[tuple[str, str]] = field(default_factory=list)
    # Токены, которые больше не действуют (приложение удалено).
    dead_tokens: list[str] = field(default_factory=list)


def _headers(access_token: str) -> dict[str, str]:
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    return headers


def log_expo_errors(errors: Counter[str], *, stage: str, examples: dict[str, str]) -> None:
    """Одна строка лога на вид ошибки, а не на каждое сообщение."""
    for error, count in errors.items():
        level = logging.ERROR if error in ALERT_ERRORS else logging.WARNING
        logger.log(level, "Push: Expo %s — %s × %d: %s", stage, error, count, examples.get(error, ""))


def send_expo(messages: list[dict[str, Any]], *, url: str, access_token: str = "") -> SendResult:
    """Отправляет сообщения в Expo.

    Ошибки сети и 5xx поднимаются наружу — сообщение останется в очереди
    и будет повторено воркером.
    """
    result = SendResult()
    errors: Counter[str] = Counter()
    examples: dict[str, str] = {}
    with httpx.Client(timeout=15) as client:
        for start in range(0, len(messages), _EXPO_BATCH):
            chunk = messages[start:start + _EXPO_BATCH]
            response = client.post(url, json=chunk, headers=_headers(access_token))
            response.raise_for_status()
            tickets = response.json().get("data") or []
            for message, ticket in zip(chunk, tickets, strict=False):
                if ticket.get("status") == "ok":
                    if ticket.get("id"):
                        result.tickets.append((str(ticket["id"]), message["to"]))
                    continue
                error = (ticket.get("details") or {}).get("error") or "Unknown"
                if error == "DeviceNotRegistered":
                    result.dead_tokens.append(message["to"])
                else:
                    errors[error] += 1
                    examples.setdefault(error, str(ticket.get("message") or ""))
    log_expo_errors(errors, stage="отклонил сообщение", examples=examples)
    return result


@dataclass
class ReceiptsResult:
    # Тикеты, по которым пришла квитанция — их больше не нужно проверять.
    checked: list[str] = field(default_factory=list)
    dead_tokens: list[str] = field(default_factory=list)
    errors: Counter[str] = field(default_factory=Counter)
    examples: dict[str, str] = field(default_factory=dict)


def fetch_receipts(ticket_ids: list[str], *, url: str, access_token: str = "") -> dict[str, dict[str, Any]]:
    """Квитанции Expo по номерам тикетов. Ещё не готовых в ответе нет."""
    receipts: dict[str, dict[str, Any]] = {}
    with httpx.Client(timeout=30) as client:
        for start in range(0, len(ticket_ids), EXPO_RECEIPTS_BATCH):
            chunk = ticket_ids[start:start + EXPO_RECEIPTS_BATCH]
            response = client.post(url, json={"ids": chunk}, headers=_headers(access_token))
            response.raise_for_status()
            receipts.update(response.json().get("data") or {})
    return receipts


def classify_receipts(tickets: dict[str, str], receipts: dict[str, dict[str, Any]]) -> ReceiptsResult:
    """tickets — номер тикета → токен; receipts — ответ fetch_receipts."""
    result = ReceiptsResult()
    for ticket_id, token in tickets.items():
        receipt = receipts.get(ticket_id)
        if receipt is None:
            continue
        result.checked.append(ticket_id)
        if receipt.get("status") == "ok":
            continue
        error = (receipt.get("details") or {}).get("error") or "Unknown"
        if error == "DeviceNotRegistered":
            result.dead_tokens.append(token)
        else:
            result.errors[error] += 1
            result.examples.setdefault(error, str(receipt.get("message") or ""))
    return result
