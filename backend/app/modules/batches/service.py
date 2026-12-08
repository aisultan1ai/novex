"""«Несколько отправлений»: пакетный расчёт, создание заказов пакета, оплата.

Каждая строка пакета проходит тот же путь, что одиночный заказ (расчёт →
выбор тарифа → черновик → данные отправления → к оплате), теми же сервисами.
Отличия:
  * одинаковые строки считаются у перевозчиков один раз, не больше
    _QUOTE_CONCURRENCY расчётов параллельно (лимиты Exline/CSE);
  * пересчёт при оформлении — только для CSE: его пересчёт учитывает платные
    услуги («объявленная ценность» / «страхование») и тип доставки, которых нет
    в первичном расчёте. Пересчёт остальных перевозчиков учитывает только вес и
    габариты — он вернул бы ту же цену (их совпадение с расчётом проверяется:
    изменили вес/город — «пересчитайте»), а для Exline это был бы лишний живой
    запрос на каждую строку;
  * оплата — один перевод / один чек / одно одобрение на весь пакет, но под
    капотом у каждого заказа своя транзакция (возвраты, карточка заказа и
    отправка перевозчику работают как для одиночного заказа);
  * уведомления о статусах оплаты — одно на пакет, а не по каждому заказу.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.common.time_utils import utcnow
from app.core.db import AsyncSessionLocal
from app.core.exceptions import NotFoundError, NovexException, ValidationError
from app.core.i18n import Bi
from app.modules.batches.models import OrderBatch
from app.modules.batches.schemas import (
    BatchCreateRequest,
    BatchListItem,
    BatchOrderItem,
    BatchQuoteRequest,
    BatchQuoteResponse,
    BatchQuoteRow,
    BatchQuoteRowResult,
    BatchResponse,
    BatchState,
)
from app.modules.notifications.service import quiet_order_notifications
from app.modules.orders.models import OrderDraft
from app.modules.orders.schemas import CreateDraftFromQuoteRequest, UpdateShipmentDetailsRequest
from app.modules.orders.service import OrdersService
from app.modules.quotes.models import QuoteSession, RateQuote
from app.modules.quotes.schemas import QuoteSelectionRequest, ShippingQuoteRequest
from app.modules.quotes.service import QuotesService

logger = logging.getLogger(__name__)

# Параллельные расчёты у перевозчиков. Каждый идёт в своей async-сессии БД;
# пул async-движка — 3 + 3 overflow, одна сессия уже у самого запроса.
_QUOTE_CONCURRENCY = 3

_UNPAID = ("ready_for_checkout", "awaiting_payment", "payment_rejected")

_quotes = QuotesService()
_orders = OrdersService()


def _norm(s: str) -> str:
    return " ".join(s.split()).lower()


def _row_key(shipment_type: str, r: BatchQuoteRow) -> tuple:
    dims = (r.width_cm, r.height_cm, r.depth_cm) if shipment_type == "parcel" else (0, 0, 0)
    return (_norm(r.to_city), Decimal(r.weight_kg), r.quantity, *(Decimal(d) for d in dims))


@dataclass
class BatchPaymentInfo:
    batch: OrderBatch
    amount_due: Decimal
    payment_ids: list[int]


class BatchesService:
    # ── Расчёт ────────────────────────────────────────────────────────────────

    async def quote(self, db: AsyncSession, req: BatchQuoteRequest) -> BatchQuoteResponse:
        def payload(r: BatchQuoteRow) -> ShippingQuoteRequest:
            parcel = req.shipment_type == "parcel"
            return ShippingQuoteRequest(
                from_country="KZ", from_city=req.from_city, to_country="KZ", to_city=r.to_city,
                shipment_type=req.shipment_type, weight_kg=r.weight_kg, quantity=r.quantity,
                width_cm=r.width_cm if parcel else Decimal("0"),
                height_cm=r.height_cm if parcel else Decimal("0"),
                depth_cm=r.depth_cm if parcel else Decimal("0"),
            )

        unique: dict[tuple, ShippingQuoteRequest] = {}
        for r in req.rows:
            unique.setdefault(_row_key(req.shipment_type, r), payload(r))

        sem = asyncio.Semaphore(_QUOTE_CONCURRENCY)

        async def run(key: tuple, p: ShippingQuoteRequest):
            async with sem:
                # Своя сессия: одну AsyncSession нельзя использовать из
                # нескольких корутин одновременно.
                async with AsyncSessionLocal() as s:
                    try:
                        return key, await QuotesService.engine_quotes(s, p)
                    except Exception:
                        logger.exception("batch quote failed: to=%s", p.to_city)
                        return key, []

        prices = dict(await asyncio.gather(*(run(k, p) for k, p in unique.items())))
        logger.info("Batch quote: rows=%d unique=%d", len(req.rows), len(unique))

        rows: list[BatchQuoteRowResult] = []
        for i, r in enumerate(req.rows):
            quotes = prices.get(_row_key(req.shipment_type, r)) or []
            if not quotes:
                rows.append(BatchQuoteRowResult(index=i, error="Нет тарифов для этого направления"))
                continue
            # У каждой строки своя сессия расчёта: черновик заказа уникален по
            # (клиент, сессия), а цена с наценкой фиксируется в её тарифах.
            resp = await _quotes.persist_quotes(db, payload(r), quotes)
            rows.append(BatchQuoteRowResult(
                index=i, quote_session_id=resp.quote_session_id, public_token=resp.public_token,
                quotes=resp.quotes,
            ))
        return BatchQuoteResponse(rows=rows)

    # ── Создание пакета ───────────────────────────────────────────────────────

    def _validate_rows(self, db: Session, req: BatchCreateRequest) -> list[QuoteSession]:
        """Проверить ВСЕ строки до создания первого заказа."""
        sessions: list[QuoteSession] = []
        now = utcnow()
        first: QuoteSession | None = None
        for i, row in enumerate(req.rows, start=1):
            qs = db.get(QuoteSession, row.quote_session_id)
            if qs is None or qs.public_token != row.public_token:
                raise ValidationError(f"Строка {i}: расчёт не найден — пересчитайте.")
            if qs.expires_at and qs.expires_at < now:
                raise ValidationError(f"Строка {i}: расчёт устарел — пересчитайте.")
            rate = db.get(RateQuote, row.rate_quote_id)
            if rate is None or rate.quote_session_id != qs.id:
                raise ValidationError(f"Строка {i}: тариф не найден — выберите тариф заново.")
            first = first or qs
            if qs.shipment_type != first.shipment_type or _norm(qs.from_city) != _norm(first.from_city):
                raise ValidationError(f"Строка {i}: в пакете один город отправления и один тип отправления.")
            # Для не-CSE пересчёт при оформлении не делается, поэтому параметры
            # обязаны совпадать с расчётом — иначе цена была бы не та.
            if _norm(req.sender.city) != _norm(qs.from_city) or _norm(row.recipient.city) != _norm(qs.to_city):
                raise ValidationError(f"Строка {i}: город не совпадает с расчётом — пересчитайте.")
            pkg = row.package
            same = Decimal(pkg.weight_kg) == qs.weight_kg and pkg.quantity == qs.quantity
            if qs.shipment_type == "parcel":
                same = same and (
                    Decimal(pkg.width_cm), Decimal(pkg.height_cm), Decimal(pkg.depth_cm)
                ) == (qs.width_cm, qs.height_cm, qs.depth_cm)
            if not same:
                raise ValidationError(f"Строка {i}: вес или габариты изменились после расчёта — пересчитайте.")
            if db.scalar(select(OrderDraft.id).where(OrderDraft.quote_session_id == qs.id)):
                raise ValidationError(f"Строка {i}: по этому расчёту уже оформлен заказ — пересчитайте.")
            sessions.append(qs)
        return sessions

    def create(self, db: Session, *, user_id: int, req: BatchCreateRequest) -> OrderBatch:
        sessions = self._validate_rows(db, req)

        batch = OrderBatch(
            user_id=user_id, mode=req.mode, shipment_type=sessions[0].shipment_type,
            from_city=sessions[0].from_city, orders_count=len(req.rows),
            total_amount=Decimal("0"), currency="KZT",
        )
        db.add(batch)
        db.commit()
        batch_id = batch.id

        created: list[int] = []
        try:
            for i, row in enumerate(req.rows, start=1):
                try:
                    _quotes.select_quote(
                        db, quote_session_id=row.quote_session_id,
                        payload=QuoteSelectionRequest(rate_quote_id=row.rate_quote_id),
                    )
                    draft = _orders.create_draft_from_quote(
                        db, user_id=user_id,
                        payload=CreateDraftFromQuoteRequest(
                            quote_session_id=row.quote_session_id, public_token=row.public_token,
                        ),
                    )
                    created.append(draft.draft_id)
                    # Отправителя в адресную книгу сохраняем один раз, а не на
                    # каждой строке.
                    sender = req.sender if i == 1 else req.sender.model_copy(update={"save_to_address_book": False})
                    # CSE: пересчёт как в обычном оформлении (доп. услуги и тип
                    # доставки меняют цену). Один раз — на шаге данных отправления:
                    # повтор на шаге оплаты с теми же входными данными дал бы
                    # ту же цену ценой ещё одного запроса к CSE.
                    is_cse = (draft.carrier_code_snapshot or "").lower() == "cse"
                    _orders.update_shipment_details(
                        db, user_id=user_id, draft_id=draft.draft_id,
                        payload=UpdateShipmentDetailsRequest(
                            sender=sender, recipient=row.recipient, packages=[row.package], pd_consent=True,
                        ),
                        recalc=is_cse,
                    )
                    _orders.proceed_to_checkout(db, user_id=user_id, draft_id=draft.draft_id, recalc=False)
                    order = db.get(OrderDraft, draft.draft_id)
                    if order is None:
                        raise NotFoundError("Заказ не найден")
                    order.batch_id = batch.id
                    db.commit()
                except NovexException as exc:
                    raise ValidationError(f"Строка {i}: {exc}") from exc
        except Exception:
            db.rollback()
            self._abort(db, batch_id, created)
            raise

        orders = db.scalars(select(OrderDraft).where(OrderDraft.batch_id == batch.id)).all()
        batch.total_amount = sum((o.price_snapshot for o in orders), Decimal("0"))
        batch.currency = orders[0].currency_snapshot if orders else "KZT"
        db.commit()
        db.refresh(batch)
        logger.info("Batch %s created: user=%s orders=%s total=%s", batch.id, user_id, len(orders), batch.total_amount)
        return batch

    def _abort(self, db: Session, batch_id: int, created: list[int]) -> None:
        """Сбой посреди пакета: уже созданные заказы отменяем (они ещё не оплачены
        и не отправлены), пакет удаляем — клиент получает ошибку и пробует снова."""
        from app.common.status_machine import can_transition

        try:
            for oid in created:
                order = db.get(OrderDraft, oid)
                if order and can_transition(order.status, "cancelled"):
                    order.status = "cancelled"
                if order:
                    order.batch_id = None
            batch = db.get(OrderBatch, batch_id)
            if batch is not None:
                db.delete(batch)
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("Batch %s: cleanup after failure failed (orders %s)", batch_id, created)

    # ── Чтение ────────────────────────────────────────────────────────────────

    def get_owned(self, db: Session, *, user_id: int, batch_id: int) -> OrderBatch:
        batch = db.get(OrderBatch, batch_id)
        if batch is None or batch.user_id != user_id:
            raise NotFoundError("Пакет не найден.")
        return batch

    def orders(self, db: Session, batch_id: int) -> list[OrderDraft]:
        return list(db.scalars(
            select(OrderDraft).where(OrderDraft.batch_id == batch_id).order_by(OrderDraft.id)
        ).all())

    @staticmethod
    def state(orders: list[OrderDraft]) -> BatchState:
        active = [o for o in orders if o.status != "cancelled"]
        if not active:
            return "cancelled"
        statuses = {o.status for o in active}
        if "ready_for_checkout" in statuses:
            return "awaiting_checkout"
        if "payment_under_review" in statuses:
            return "payment_under_review"
        if "payment_rejected" in statuses:
            return "payment_rejected"
        if "awaiting_payment" in statuses:
            return "awaiting_payment"
        return "paid"

    def to_response(self, db: Session, batch: OrderBatch, *, admin: bool = False) -> BatchResponse:
        from app.modules.shipments.models import Shipment

        orders = self.orders(db, batch.id)
        ids = [o.id for o in orders]
        tracking = {
            s.order_draft_id: s.tracking_number
            for s in db.scalars(select(Shipment).where(Shipment.order_draft_id.in_(ids or [0]))).all()
        }
        items = []
        for o in orders:
            recipient = next((p for p in o.parties if p.role == "recipient"), None)
            items.append(BatchOrderItem(
                id=o.id, status=o.status, recipient_name=recipient.full_name if recipient else None,
                to_city=o.to_city_snapshot, carrier_name=o.carrier_name_snapshot,
                tariff_name=o.tariff_name_snapshot, price=o.price_snapshot, currency=o.currency_snapshot,
                tracking_number=tracking.get(o.id), dispatch_error=o.dispatch_error,
            ))
        return BatchResponse(
            id=batch.id, mode=batch.mode, shipment_type=batch.shipment_type, from_city=batch.from_city,
            orders_count=batch.orders_count, total_amount=batch.total_amount, currency=batch.currency,
            created_at=batch.created_at, payment_reference=batch.payment_reference,
            state=self.state(orders),
            amount_due=sum((o.price_snapshot for o in orders if o.status in _UNPAID), Decimal("0")),
            orders=items,
            carrier_pickup_number=batch.carrier_pickup_number,
            carrier_pickup_status=batch.carrier_pickup_status,
            # Текст ошибки перевозчика — только админу.
            carrier_pickup_error=batch.carrier_pickup_error if admin else None,
        )

    def list_for_user(self, db: Session, user_id: int) -> list[BatchListItem]:
        batches = db.scalars(
            select(OrderBatch).where(OrderBatch.user_id == user_id).order_by(OrderBatch.id.desc()).limit(200)
        ).all()
        out = []
        for b in batches:
            out.append(BatchListItem(
                id=b.id, orders_count=b.orders_count, total_amount=b.total_amount, currency=b.currency,
                created_at=b.created_at, state=self.state(self.orders(db, b.id)),
            ))
        return out

    # ── Оплата переводом ──────────────────────────────────────────────────────

    def initiate_bank_transfer(self, db: Session, *, user_id: int, batch_id: int) -> BatchPaymentInfo:
        """Один перевод за весь пакет: у каждого неоплаченного заказа — своя
        транзакция, у всех одно назначение платежа NOVEX-P000123."""
        from app.modules.payments.payment_service import PaymentService
        from app.modules.payments.transaction_models import PaymentTransaction, TxStatus

        batch = self.get_owned(db, user_id=user_id, batch_id=batch_id)
        svc = PaymentService()
        payment_ids: list[int] = []
        due = Decimal("0")
        for order in self.orders(db, batch.id):
            if order.status not in _UNPAID:
                continue
            if order.status == "payment_rejected":
                # Чек отклонили — транзакция та же, клиент загрузит новый чек.
                tx = db.scalar(
                    select(PaymentTransaction)
                    .where(
                        PaymentTransaction.order_id == order.id,
                        PaymentTransaction.status == TxStatus.PAYMENT_REJECTED,
                    )
                    .order_by(PaymentTransaction.id.desc())
                )
            else:
                tx = svc.initiate_bank_transfer(db, order=order, user_id=user_id)
            if tx is None:
                continue
            tx.payment_reference = batch.payment_reference
            payment_ids.append(tx.id)
            due += tx.amount
        if not payment_ids:
            raise ValidationError("В пакете нет заказов, ожидающих оплаты.")
        db.commit()
        return BatchPaymentInfo(batch=batch, amount_due=due, payment_ids=payment_ids)

    def submit_proof(
        self, db: Session, *, user_id: int, batch_id: int, file_url: str, file_name: str,
        file_mime_type: str, file_size: int, comment: str | None,
    ) -> int:
        """Один чек на пакет → у каждой ожидающей транзакции своя запись чека
        (на тот же файл); заказы уходят на проверку. Возвращает число заказов."""
        from app.modules.payments.payment_service import PaymentService
        from app.modules.payments.transaction_models import PaymentTransaction, TxStatus

        batch = self.get_owned(db, user_id=user_id, batch_id=batch_id)
        svc = PaymentService()
        count = 0
        with quiet_order_notifications():
            for order in self.orders(db, batch.id):
                if order.status not in ("awaiting_payment", "payment_rejected"):
                    continue
                tx = db.scalar(
                    select(PaymentTransaction)
                    .where(
                        PaymentTransaction.order_id == order.id,
                        PaymentTransaction.status.in_([TxStatus.AWAITING_PAYMENT, TxStatus.PAYMENT_REJECTED]),
                    )
                    .order_by(PaymentTransaction.id.desc())
                )
                if tx is None:
                    continue
                svc.submit_proof(
                    db, payment_id=tx.id, order_id=order.id, user_id=user_id, file_url=file_url,
                    file_name=file_name, file_mime_type=file_mime_type, file_size=file_size, comment=comment,
                )
                count += 1
        return count

    def has_payable_proof_target(self, db: Session, *, user_id: int, batch_id: int) -> bool:
        batch = self.get_owned(db, user_id=user_id, batch_id=batch_id)
        return any(o.status in ("awaiting_payment", "payment_rejected") for o in self.orders(db, batch.id))

    # ── Оплата по договору ────────────────────────────────────────────────────

    def pay_by_contract(self, db: Session, *, user_id: int, batch_id: int) -> list:
        """Все неоплаченные заказы пакета — по договору. Возвращает [(order, job)]."""
        from app.modules.contracts.service import ContractsService

        batch = self.get_owned(db, user_id=user_id, batch_id=batch_id)
        contracts = ContractsService()
        if contracts.usable_contract(db, user_id) is None:
            raise ValidationError("Оплата по договору недоступна: нет действующего договора.")
        done = []
        with quiet_order_notifications():
            for order in self.orders(db, batch.id):
                if order.status in _UNPAID:
                    done.append(contracts.pay_by_contract(db, user_id=user_id, order_id=order.id))
        if not done:
            raise ValidationError("В пакете нет заказов, ожидающих оплаты.")
        self._notify(db, batch, "paid")
        db.commit()
        return done

    # ── Админ: проверка чека пакета ───────────────────────────────────────────

    def _under_review_payment_ids(self, db: Session, batch_id: int) -> list[int]:
        from app.modules.payments.transaction_models import PaymentTransaction, TxStatus

        return list(db.scalars(
            select(PaymentTransaction.id)
            .join(OrderDraft, OrderDraft.id == PaymentTransaction.order_id)
            .where(OrderDraft.batch_id == batch_id, PaymentTransaction.status == TxStatus.PAYMENT_UNDER_REVIEW)
            .order_by(PaymentTransaction.id)
        ).all())

    def admin_approve(self, db: Session, *, batch_id: int, admin_id: int) -> int:
        from app.modules.payments.payment_service import PaymentService

        batch = db.get(OrderBatch, batch_id)
        if batch is None:
            raise NotFoundError("Пакет не найден.")
        ids = self._under_review_payment_ids(db, batch_id)
        if not ids:
            raise ValidationError("В пакете нет оплат на проверке.")
        svc = PaymentService()
        with quiet_order_notifications():
            for pid in ids:
                svc.admin_approve(db, payment_id=pid, admin_id=admin_id)
        self._notify(db, batch, "paid")
        db.commit()
        return len(ids)

    def admin_reject(self, db: Session, *, batch_id: int, admin_id: int, reason: str) -> int:
        from app.modules.payments.payment_service import PaymentService

        batch = db.get(OrderBatch, batch_id)
        if batch is None:
            raise NotFoundError("Пакет не найден.")
        ids = self._under_review_payment_ids(db, batch_id)
        if not ids:
            raise ValidationError("В пакете нет оплат на проверке.")
        svc = PaymentService()
        with quiet_order_notifications():
            for pid in ids:
                svc.admin_reject(db, payment_id=pid, admin_id=admin_id, reject_reason=reason)
        self._notify(db, batch, "payment_rejected", reason=reason)
        db.commit()
        return len(ids)

    # ── Одно уведомление на пакет ─────────────────────────────────────────────

    def _notify(self, db: Session, batch: OrderBatch, event: str, reason: str | None = None) -> None:
        from app.modules.notifications.repository import NotificationsRepository

        n = batch.id
        if event == "paid":
            title = Bi(f"Несколько отправлений #{n}: оплата подтверждена",
                       f"Бірнеше жөнелтілім #{n}: төлем расталды")
            body = Bi("Заказы переданы в отправку. Трек-номера появятся в каждом заказе.",
                      "Тапсырыстар жөнелтуге берілді. Трек-нөмірлер әр тапсырыста пайда болады.")
        else:
            title = Bi(f"Несколько отправлений #{n}: чек отклонён",
                       f"Бірнеше жөнелтілім #{n}: түбіртек қабылданбады")
            body = Bi(f"Причина: {reason}. Загрузите корректный чек.",
                      f"Себебі: {reason}. Дұрыс түбіртекті жүктеңіз.")
        NotificationsRepository().create(
            db, user_id=batch.user_id, type="batch_status", title=title, body=body,
            link_url=f"/dashboard/batches/{n}",
        )
