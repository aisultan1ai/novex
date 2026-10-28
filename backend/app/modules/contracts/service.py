"""Клиенты по договору: оплата заказа по договору, начисления, закрытие долга."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.common.time_utils import utcnow
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.modules.contracts.models import (
    CHARGE_CANCELLED,
    CHARGE_PAID,
    CHARGE_REFUND_PENDING,
    CHARGE_UNPAID,
    CONTRACT_ACTIVE,
    CONTRACT_STATUSES,
    ContractCharge,
    ContractSettlement,
    CustomerContract,
)
from app.modules.orders.models import OrderDraft

logger = logging.getLogger(__name__)

# Из каких статусов заказ можно оплатить по договору. Чек на проверке
# (payment_under_review) — нельзя: клиент уже платит переводом.
CONTRACT_PAYABLE_STATUSES = ("ready_for_checkout", "awaiting_payment", "payment_rejected")


@dataclass
class ContractInput:
    contract_number: str
    contract_date: date
    valid_until: date | None = None
    payment_terms_days: int | None = None
    status: str = CONTRACT_ACTIVE
    comment: str | None = None


@dataclass
class ChargeFilter:
    user_id: int | None = None
    date_from: date | None = None
    date_to: date | None = None
    status: str | None = None


def _day_start(d: date) -> datetime:
    return datetime.combine(d, time.min)


class ContractsService:
    # ── Договор ───────────────────────────────────────────────────────────────

    def get_contract(self, db: Session, user_id: int) -> CustomerContract | None:
        return db.scalar(select(CustomerContract).where(CustomerContract.user_id == user_id))

    def usable_contract(self, db: Session, user_id: int, today: date | None = None) -> CustomerContract | None:
        """Договор, по которому клиент может оформить заказ сегодня, или None."""
        contract = self.get_contract(db, user_id)
        if contract and contract.is_usable_on(today or utcnow().date()):
            return contract
        return None

    def upsert_contract(
        self, db: Session, *, user_id: int, data: ContractInput, admin_id: int
    ) -> tuple[CustomerContract, dict | None]:
        """Создать или изменить договор клиента. Возвращает (договор, прежние значения)."""
        if data.status not in CONTRACT_STATUSES:
            raise ValidationError("Неизвестный статус договора.")
        if not data.contract_number.strip():
            raise ValidationError("Укажите номер договора.")
        if data.valid_until and data.valid_until < data.contract_date:
            raise ValidationError("Срок действия договора не может быть раньше даты договора.")
        if data.payment_terms_days is not None and data.payment_terms_days < 0:
            raise ValidationError("Отсрочка не может быть отрицательной.")

        contract = self.get_contract(db, user_id)
        old = self.to_dict(contract) if contract else None
        if contract is None:
            contract = CustomerContract(user_id=user_id)
            db.add(contract)
        contract.contract_number = data.contract_number.strip()
        contract.contract_date = data.contract_date
        contract.valid_until = data.valid_until
        contract.payment_terms_days = data.payment_terms_days
        contract.status = data.status
        contract.comment = (data.comment or "").strip() or None
        contract.updated_by_user_id = admin_id
        db.flush()
        return contract, old

    @staticmethod
    def to_dict(c: CustomerContract) -> dict:
        return {
            "id": c.id,
            "user_id": c.user_id,
            "contract_number": c.contract_number,
            "contract_date": c.contract_date.isoformat(),
            "valid_until": c.valid_until.isoformat() if c.valid_until else None,
            "payment_terms_days": c.payment_terms_days,
            "status": c.status,
            "comment": c.comment,
        }

    # ── Оплата заказа по договору ─────────────────────────────────────────────

    def pay_by_contract(self, db: Session, *, user_id: int, order_id: int):
        """Оформить заказ по договору: заказ → paid, задание на отправку, начисление.

        Возвращает (order, dispatch_job). Коммитит; после commit вызывающий
        публикует задание (``publish_dispatch``).
        """
        from app.modules.payments.payment_service import mark_order_paid
        from app.modules.payments.transaction_models import (
            PaymentStatusHistory,
            PaymentTransaction,
            TxStatus,
        )

        order = db.scalar(select(OrderDraft).where(OrderDraft.id == order_id).with_for_update())
        if order is None or order.user_id != user_id:
            raise NotFoundError("Заказ не найден.")

        if db.scalar(select(ContractCharge.id).where(ContractCharge.order_id == order.id)):
            raise ConflictError("Заказ уже оформлен по договору.")

        contract = self.usable_contract(db, user_id)
        if contract is None:
            raise ValidationError("Оплата по договору недоступна: нет действующего договора.")

        if order.status not in CONTRACT_PAYABLE_STATUSES:
            raise ValidationError("Этот заказ нельзя оформить по договору.")

        # Клиент начинал оплату переводом, но передумал: открытую транзакцию
        # (без чека на проверке) отменяем, чтобы она не висела у операторов.
        open_txs = db.scalars(
            select(PaymentTransaction).where(
                PaymentTransaction.order_id == order.id,
                PaymentTransaction.status.in_(
                    [TxStatus.UNPAID, TxStatus.AWAITING_PAYMENT, TxStatus.PAYMENT_REJECTED]
                ),
            )
        ).all()
        for tx in open_txs:
            db.add(PaymentStatusHistory(
                payment_id=tx.id,
                old_status=tx.status,
                new_status=TxStatus.CANCELLED,
                changed_by_user_id=user_id,
                comment="Клиент выбрал оплату по договору",
            ))
            tx.status = TxStatus.CANCELLED

        dispatch_job = mark_order_paid(
            db,
            order=order,
            amount=order.price_snapshot,
            currency=order.currency_snapshot,
            changed_by_user_id=user_id,
            source="contract",
            comment=f"Оплата по договору № {contract.contract_number}",
            allowed_from=CONTRACT_PAYABLE_STATUSES,
        )
        db.add(ContractCharge(
            contract_id=contract.id,
            user_id=user_id,
            order_id=order.id,
            amount=order.price_snapshot,
            currency=order.currency_snapshot,
            status=CHARGE_UNPAID,
        ))
        db.commit()
        db.refresh(order)
        logger.info("Order %s paid by contract %s (user %s)", order.id, contract.id, user_id)
        return order, dispatch_job

    def on_order_cancelled(self, db: Session, order_id: int) -> None:
        """Заказ отменён: неоплаченное начисление аннулируется, оплаченное — к возврату.

        Вызывается из CancellationsService._finalize_cancellation; не коммитит.
        """
        charge = db.scalar(select(ContractCharge).where(ContractCharge.order_id == order_id))
        if charge is None:
            return
        if charge.status == CHARGE_UNPAID:
            charge.status = CHARGE_CANCELLED
        elif charge.status == CHARGE_PAID:
            charge.status = CHARGE_REFUND_PENDING

    # ── Начисления и задолженность ───────────────────────────────────────────

    def _charges_query(self, f: ChargeFilter):
        q = select(ContractCharge)
        if f.user_id is not None:
            q = q.where(ContractCharge.user_id == f.user_id)
        if f.status:
            q = q.where(ContractCharge.status == f.status)
        if f.date_from:
            q = q.where(ContractCharge.created_at >= _day_start(f.date_from))
        if f.date_to:
            q = q.where(ContractCharge.created_at < _day_start(f.date_to + timedelta(days=1)))
        return q

    def list_charges(
        self, db: Session, f: ChargeFilter, *, page: int = 1, size: int = 50
    ) -> tuple[list[ContractCharge], int, dict]:
        """Начисления по фильтру + итоги (по всем подходящим, а не по странице)."""
        q = self._charges_query(f)
        total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
        items = list(db.scalars(
            q.order_by(ContractCharge.created_at.desc(), ContractCharge.id.desc())
            .offset((page - 1) * size).limit(size)
        ).all())
        sub = q.subquery()
        sums: dict[str, Decimal] = {
            status: amount
            for status, amount in db.execute(
                select(sub.c.status, func.coalesce(func.sum(sub.c.amount), 0)).group_by(sub.c.status)
            ).all()
        }
        totals = {
            "unpaid": Decimal(sums.get(CHARGE_UNPAID, 0)),
            "paid": Decimal(sums.get(CHARGE_PAID, 0)),
            "cancelled": Decimal(sums.get(CHARGE_CANCELLED, 0)),
            "refund_pending": Decimal(sums.get(CHARGE_REFUND_PENDING, 0)),
        }
        return items, total, totals

    def all_charges(self, db: Session, f: ChargeFilter, limit: int) -> list[ContractCharge]:
        return list(db.scalars(
            self._charges_query(f).order_by(ContractCharge.created_at, ContractCharge.id).limit(limit)
        ).all())

    def debt(self, db: Session, user_id: int) -> tuple[Decimal, int]:
        """(сумма, количество) неоплаченных начислений клиента."""
        row = db.execute(
            select(func.coalesce(func.sum(ContractCharge.amount), 0), func.count())
            .where(ContractCharge.user_id == user_id, ContractCharge.status == CHARGE_UNPAID)
        ).one()
        return Decimal(row[0]), int(row[1])

    # ── Закрытие долга пачкой ─────────────────────────────────────────────────

    def settle(
        self,
        db: Session,
        *,
        user_id: int,
        charge_ids: list[int],
        paid_on: date,
        admin_id: int,
        payment_reference: str | None = None,
        comment: str | None = None,
        period_from: date | None = None,
        period_to: date | None = None,
    ) -> ContractSettlement:
        """Отметить оплаченными выбранные начисления клиента одним закрытием."""
        ids = sorted(set(charge_ids))
        if not ids:
            raise ValidationError("Выберите начисления для закрытия.")
        charges = list(db.scalars(
            select(ContractCharge).where(ContractCharge.id.in_(ids)).with_for_update()
        ).all())
        if len(charges) != len(ids) or any(c.user_id != user_id for c in charges):
            raise ValidationError("Начисления не найдены или принадлежат другому клиенту.")
        if any(c.status != CHARGE_UNPAID for c in charges):
            raise ValidationError("Закрыть можно только неоплаченные начисления.")
        currencies = {c.currency for c in charges}
        if len(currencies) != 1:
            raise ValidationError("Начисления в разных валютах закрываются отдельно.")

        settlement = ContractSettlement(
            user_id=user_id,
            period_from=period_from,
            period_to=period_to,
            total_amount=sum((c.amount for c in charges), Decimal("0")),
            currency=currencies.pop(),
            charges_count=len(charges),
            payment_reference=(payment_reference or "").strip() or None,
            paid_on=paid_on,
            comment=(comment or "").strip() or None,
            created_by_user_id=admin_id,
        )
        db.add(settlement)
        db.flush()
        now = utcnow()
        for c in charges:
            c.status = CHARGE_PAID
            c.paid_at = now
            c.settlement_id = settlement.id
        db.flush()
        return settlement

    def list_settlements(self, db: Session, user_id: int | None = None, limit: int = 100) -> list[ContractSettlement]:
        q = select(ContractSettlement)
        if user_id is not None:
            q = q.where(ContractSettlement.user_id == user_id)
        return list(db.scalars(q.order_by(ContractSettlement.created_at.desc()).limit(limit)).all())
