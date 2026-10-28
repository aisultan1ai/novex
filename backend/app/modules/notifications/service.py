from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy.orm import Session

from app.modules.notifications.repository import NotificationsRepository
from app.modules.notifications.schemas import (
    NotificationListResponse,
    NotificationResponse,
)

logger = logging.getLogger(__name__)

# Пакетные операции с оплатой (20 заказов разом) не должны слать клиенту
# 20 одинаковых уведомлений и писем — внутри quiet_order_notifications()
# уведомления по отдельным заказам пропускаются, вызывающий шлёт одно общее.
_quiet_order_notifications: ContextVar[bool] = ContextVar("quiet_order_notifications", default=False)


@contextmanager
def quiet_order_notifications() -> Iterator[None]:
    token = _quiet_order_notifications.set(True)
    try:
        yield
    finally:
        _quiet_order_notifications.reset(token)

_STATUS_TITLES: dict[str, str] = {
    "paid": "Оплата подтверждена",
    "awaiting_payment": "Ожидание оплаты",
    "payment_under_review": "Чек на проверке",
    "payment_rejected": "Чек отклонён - требуется повторная оплата",
    "ready_for_checkout": "Готов к оформлению",
    "sent_to_carrier": "Передан перевозчику",
    "picked_up": "Забран перевозчиком",
    "in_transit": "В пути",
    "out_for_delivery": "Курьер выехал к получателю",
    "arrived": "Прибыл в пункт выдачи",
    "delivery_failed": "Попытка доставки не удалась",
    "customs_hold": "Задержан на таможне",
    "delivered": "Доставлен",
    "cancelled": "Отменён",
    "refunded": "Средства возвращены",
    "return": "Возврат",
    "return_requested": "Запрошен возврат",
    "return_in_progress": "Возврат в пути",
    "returned": "Возвращён",
    "dispatched": "Заказ передан перевозчику",
    "dispatch_queued": "Заказ поставлен в очередь на отправку",
    "dispatch_failed": "Заказ оформлен, уточняем детали доставки",
    # Оба pending_manual* для клиента звучат одинаково — внутренняя разница
    # (нет API у перевозчика vs требуется ручной push) видна только админам.
    "pending_manual": "Заказ оформлен, передаётся перевозчику",
    "pending_manual_dispatch": "Заказ оформлен, передаётся перевозчику",
}

_STATUS_TITLES_KK: dict[str, str] = {
    "paid": "Төлем расталды",
    "awaiting_payment": "Төлемді күтуде",
    "payment_under_review": "Түбіртек тексерілуде",
    "payment_rejected": "Түбіртек қабылданбады — қайта төлеу қажет",
    "ready_for_checkout": "Рәсімдеуге дайын",
    "sent_to_carrier": "Тасымалдаушыға берілді",
    "picked_up": "Тасымалдаушы алып кетті",
    "in_transit": "Жолда",
    "out_for_delivery": "Курьер алушыға шықты",
    "arrived": "Беру пунктіне келді",
    "delivery_failed": "Жеткізу әрекеті сәтсіз болды",
    "customs_hold": "Кеденде ұсталды",
    "delivered": "Жеткізілді",
    "cancelled": "Бас тартылды",
    "refunded": "Қаражат қайтарылды",
    "return": "Қайтару",
    "return_requested": "Қайтаруға сұраныс жіберілді",
    "return_in_progress": "Қайтарылуда",
    "returned": "Қайтарылды",
    "dispatched": "Тапсырыс тасымалдаушыға берілді",
    "dispatch_queued": "Тапсырыс жөнелту кезегіне қойылды",
    "dispatch_failed": "Тапсырыс рәсімделді, жеткізу мәліметтерін нақтылап жатырмыз",
    "pending_manual": "Тапсырыс рәсімделді, тасымалдаушыға берілуде",
    "pending_manual_dispatch": "Тапсырыс рәсімделді, тасымалдаушыға берілуде",
}


class NotificationsService:
    def __init__(self, repo: NotificationsRepository | None = None) -> None:
        self.repo = repo or NotificationsRepository()

    def notify_order_status(
        self,
        db: Session,
        *,
        user_id: int,
        order_id: int,
        status: str,
        reject_reason: str | None = None,
        tracking_number: str | None = None,
    ) -> None:
        if _quiet_order_notifications.get():
            return
        # Текст сразу на языке получателя (users.locale).
        kk = self.repo.user_locale(db, user_id) == "kk"
        if kk:
            title = _STATUS_TITLES_KK.get(status, f"Мәртебе жаңартылды: {status}")
        else:
            title = _STATUS_TITLES.get(status, f"Статус обновлён: {status}")
        # sent_to_carrier — момент когда у нас впервые есть трек-номер:
        # клиенту важно увидеть его в push/центре уведомлений вместе с
        # инструкцией «ждите звонка курьера», без перехода на страницу заказа.
        if status == "sent_to_carrier" and tracking_number:
            body = (
                f"#{order_id} тапсырыс тасымалдаушыға берілді. "
                f"Курьердің қоңырауын күтіңіз. Трек-нөмір: {tracking_number}"
                if kk else
                f"Заказ #{order_id} передан перевозчику. "
                f"Ожидайте звонка курьера. Трек-номер: {tracking_number}"
            )
        else:
            body = (
                f"#{order_id} тапсырыс: {title[0].lower() + title[1:]}"
                if kk else f"Заказ #{order_id}: {title.lower()}"
            )
        # Payment-adjacent statuses take the user to /checkout so they land on
        # the pay/upload-proof screen instead of the read-only order card.
        # Everything else routes to the order detail page.
        _PAYMENT_STATUSES = {"awaiting_payment", "payment_rejected", "ready_for_checkout"}
        link_url = (
            f"/checkout?draftId={order_id}"
            if status in _PAYMENT_STATUSES
            else f"/dashboard/orders/{order_id}"
        )
        self.repo.create(
            db,
            user_id=user_id,
            type="order_status",
            title=title,
            body=body,
            link_url=link_url,
        )
        logger.info(
            "Notification sent: user_id=%s order_id=%s status=%s",
            user_id,
            order_id,
            status,
        )

        self._send_order_email(
            db,
            user_id=user_id,
            order_id=order_id,
            status=status,
            reject_reason=reject_reason,
            tracking_number=tracking_number,
        )

    def _send_order_email(
        self,
        db: Session,
        *,
        user_id: int,
        order_id: int,
        status: str,
        reject_reason: str | None = None,
        tracking_number: str | None = None,
    ) -> None:
        import json

        from app.core.streams import STREAM_EMAILS, publish

        payload: dict[str, str] = {}
        if reject_reason:
            payload["reject_reason"] = reject_reason
        if tracking_number:
            payload["tracking_number"] = tracking_number

        try:
            publish(STREAM_EMAILS, {
                "user_id": str(user_id),
                "order_id": str(order_id),
                "event_type": status,
                "payload": json.dumps(payload),
            })
            logger.info(
                "Email queued to stream: user_id=%s order_id=%s status=%s",
                user_id, order_id, status,
            )
        except Exception:
            logger.exception(
                "Failed to queue email (non-fatal): user_id=%s order_id=%s status=%s",
                user_id, order_id, status,
            )

    def list_notifications(
        self, db: Session, *, user_id: int
    ) -> NotificationListResponse:
        items = self.repo.list_for_user(db, user_id=user_id)
        unread = self.repo.count_unread(db, user_id=user_id)
        return NotificationListResponse(
            items=[NotificationResponse.model_validate(n) for n in items],
            unread_count=unread,
        )

    def mark_read(self, db: Session, *, notification_id: int, user_id: int) -> None:
        self.repo.mark_read(db, notification_id=notification_id, user_id=user_id)
        db.commit()

    def mark_all_read(self, db: Session, *, user_id: int) -> int:
        count = self.repo.mark_all_read(db, user_id=user_id)
        db.commit()
        return count
