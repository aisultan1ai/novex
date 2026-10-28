"""Общий забор у перевозчика для пакета «Несколько отправлений» (T8.8).

CSE: заказ-рассылка (SaveDocuments, IsDistribution) + накладные пакета через
SaveWaybillOffice с основанием ParentOrderForWaybill — курьер забирает весь
пакет одним заказом (механизм проверен на тестовом контуре CSE 2026-10-28).

Правила:
  * включается админом в карточке перевозчика (``carriers.batch_single_pickup``),
    по умолчанию выключено — пока CSE не подтвердит, что курьер приезжает один;
  * решение принимается один раз, на первой отправке CSE-заказа пакета, и
    записывается в пакет (``carrier_pickup_status``): active / failed / skipped.
    Пакет не смешивает «общие» и «отдельные» накладные;
  * сбой создания общего заказа — заказы пакета уходят как обычно (по одному),
    ошибка видна админу в пакете;
  * накладную внутри общего заказа CSE отдельно не отменяет — отмена одного
    заказа пакета до забора отменяет у CSE общий заказ и в Novex все
    CSE-заказы пакета (cancellations.service).

Общий заказ создаётся в отдельной сессии под блокировкой строки пакета: воркеры
параллельно отправляют заказы пакета, а основная сессия воркера держит
блокировку своего заказа до конца отправки — номер должен быть зафиксирован
сразу, иначе откат при сбое накладной потеряет его и следующая попытка создаст
второй общий заказ.
"""

from __future__ import annotations

import logging
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.batches.models import OrderBatch
from app.modules.carriers.models import GROUP_PICKUP_CARRIERS, Carrier
from app.modules.orders.models import OrderDraft

logger = logging.getLogger(__name__)

PICKUP_ACTIVE = "active"
PICKUP_FAILED = "failed"
PICKUP_SKIPPED = "skipped"
PICKUP_CANCELLED = "cancelled"

# Заказы пакета, которые ещё отправятся перевозчику.
_AWAITING_DISPATCH = ("paid", "dispatch_queued", "dispatch_failed")


def _new_session() -> Session:
    from app.core.db import SessionLocal

    return SessionLocal()


def group_pickup_enabled(db: Session, carrier_code: str | None) -> bool:
    code = (carrier_code or "").lower()
    if code not in GROUP_PICKUP_CARRIERS:
        return False
    return bool(db.scalar(select(Carrier.batch_single_pickup).where(Carrier.code == code)))


def _take_window(order_data: dict) -> tuple[str, str]:
    """Окно забора: дата из заказа (не раньше сегодня), с её времени до 18:00."""
    raw = order_data.get("take_date") or ""
    day = date.today()
    start = "09:00:00"
    if raw:
        try:
            parsed = datetime.fromisoformat(raw)
            day = max(parsed.date(), day)
            if "T" in raw:
                start = parsed.strftime("%H:%M:%S")
        except ValueError:
            pass
    return f"{day.isoformat()}T{start}", f"{day.isoformat()}T18:00:00"


def ensure_group_pickup(db: Session, order: OrderDraft, creds: dict, order_data: dict) -> str | None:
    """Номер общего заказа на забор для накладной ``order`` или None — отправлять как обычно.

    Raises RuntimeError, если общий заказ пакета уже отменён: накладная к нему
    не привяжется, а создать отдельную значит вызвать второго курьера.
    """
    code = (order.carrier_code_snapshot or "").lower()
    if not order.batch_id or not group_pickup_enabled(db, code):
        return None

    from app.core.carrier_gateway_client import get_gateway_client
    from app.modules.shipments.models import Shipment

    with _new_session() as s:
        batch = s.get(OrderBatch, order.batch_id, with_for_update=True, populate_existing=True)
        if batch is None:
            return None
        if batch.carrier_pickup_status == PICKUP_ACTIVE:
            return batch.carrier_pickup_number
        if batch.carrier_pickup_status == PICKUP_CANCELLED:
            raise RuntimeError(
                f"Общий забор пакета #{batch.id} отменён — заказ не отправлен перевозчику"
            )
        if batch.carrier_pickup_status is not None:
            return None

        siblings = s.scalars(
            select(OrderDraft).where(
                OrderDraft.batch_id == batch.id,
                OrderDraft.carrier_code_snapshot == order.carrier_code_snapshot,
                OrderDraft.status != "cancelled",
            )
        ).all()
        already_sent = s.scalar(
            select(Shipment.id).where(
                Shipment.order_draft_id.in_([o.id for o in siblings] or [0]),
                Shipment.carrier_tracking_number.is_not(None),
            ).limit(1)
        )
        pending = [o for o in siblings if o.status in _AWAITING_DISPATCH]
        if already_sent is not None or len(pending) < 2:
            # Часть пакета уже ушла отдельными накладными (включили посреди
            # отправки) или отправлять вместе нечего.
            batch.carrier_pickup_status = PICKUP_SKIPPED
            s.commit()
            return None

        take_from, take_to = _take_window(order_data)
        group = {
            "sender": order_data.get("sender") or {},
            "take_date": take_from,
            "take_date_of": take_to,
            "urgency_guid": (order_data.get("recipient") or {}).get("urgency_guid") or "",
            "weight_kg": sum(float(p.weight_kg) * p.quantity for o in pending for p in o.packages),
            "places": sum(p.quantity for o in pending for p in o.packages) or len(pending),
            "comment": f"Novex: пакет {batch.payment_reference}, отправлений: {len(pending)}",
        }
        try:
            number = get_gateway_client().create_pickup_group(code, group, creds)
        except Exception as exc:
            batch.carrier_pickup_status = PICKUP_FAILED
            batch.carrier_pickup_error = str(exc)[:1000]
            s.commit()
            logger.warning(
                "batch %s: group pickup failed, orders go one by one: %s", batch.id, exc,
            )
            return None

        batch.carrier_pickup_number = number
        batch.carrier_pickup_status = PICKUP_ACTIVE
        batch.carrier_pickup_error = None
        s.commit()
        logger.info("batch %s: group pickup %s for %d orders", batch.id, number, len(pending))
        return number


def grouped_batch(db: Session, order: OrderDraft) -> OrderBatch | None:
    """Пакет с активным общим забором, если накладная ``order`` к нему привязана."""
    if not order.batch_id:
        return None
    if (order.carrier_code_snapshot or "").lower() not in GROUP_PICKUP_CARRIERS:
        return None
    batch = db.get(OrderBatch, order.batch_id)
    if batch is None or batch.carrier_pickup_status != PICKUP_ACTIVE:
        return None
    from app.modules.shipments.models import Shipment

    has_waybill = db.scalar(
        select(Shipment.id).where(
            Shipment.order_draft_id == order.id,
            Shipment.carrier_tracking_number.is_not(None),
        )
    )
    return batch if has_waybill is not None else None


def group_siblings(db: Session, batch: OrderBatch, order: OrderDraft, statuses: set[str]) -> list[OrderDraft]:
    """Остальные заказы общего забора в статусах ``statuses`` — под блокировкой, по порядку id."""
    return list(db.scalars(
        select(OrderDraft)
        .where(
            OrderDraft.batch_id == batch.id,
            OrderDraft.carrier_code_snapshot == order.carrier_code_snapshot,
            OrderDraft.id != order.id,
            OrderDraft.status.in_(statuses),
        )
        .order_by(OrderDraft.id)
        .with_for_update()
    ).all())
