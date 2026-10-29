"""Возврат денег админом (admin_refund).

* Заказ уже отменён (платёж «к возврату») — админ подтверждает, что вернул деньги.
* Заказ ещё не отменён — возврат идёт через обычную отмену: накладная сначала
  отменяется у перевозчика, иначе возврат не оформляется.
Перевозчик не вызывается — шлюз подменён.
"""
# ruff: noqa: F811 — фикстуры db / gateway импортированы и приходят параметрами

from __future__ import annotations

from decimal import Decimal

import pytest

from app.core.exceptions import ValidationError
from app.modules.cancellations.service import CancellationRequestsService
from app.modules.payments.payment_service import PaymentService
from app.modules.payments.transaction_models import PaymentTransaction, TxMethod, TxProvider, TxStatus
from app.modules.shipments.models import Shipment
from tests.integration.conftest import skip_no_db
from tests.integration.test_batch_group_pickup import (  # noqa: F401 — фикстуры
    _bank_details,
    _cse,
    _cse_batch,
    _offline,
    _side_session_on_test_connection,
    _user,
    db,
    gateway,
)

pytestmark = skip_no_db


def _paid_order(db, *, status="dispatch_queued", carrier="cse", waybill=False):
    _cse(db, enabled=False)
    user, _, orders = _cse_batch(db, n=1)
    order = orders[0]
    order.status = status
    order.carrier_code_snapshot = carrier
    if waybill:
        db.add(Shipment(order_draft_id=order.id, tracking_number=f"NVX-R-{order.id}",
                        carrier_tracking_number=f"666-0017870-{order.id:08d}"))
    tx = PaymentTransaction(order_id=order.id, provider=TxProvider.MANUAL_BANK_TRANSFER,
                            method=TxMethod.BANK_TRANSFER, amount=Decimal("5000.00"), currency="KZT",
                            status=TxStatus.PAID)
    db.add(tx)
    db.flush()
    return user, order, tx


def _refund(db, tx):
    return PaymentService().admin_refund(db, payment_id=tx.id, admin_id=_user(db).id, reason="Клиент передумал")


def test_refund_after_customer_cancellation_is_confirmed(db, gateway):
    """Главная ошибка: «к возврату» после отмены нельзя было закрыть."""
    user, order, tx = _paid_order(db, status="sent_to_carrier", waybill=True)
    CancellationRequestsService().request_cancellation(db, user_id=user.id, order_id=order.id,
                                                       reason="Передумал отправлять")
    db.refresh(tx)
    assert order.status == "cancelled" and tx.status == TxStatus.REFUND_PENDING
    gateway.cancel_invoice.reset_mock()

    _refund(db, tx)

    assert tx.status == TxStatus.REFUNDED
    assert order.status == "cancelled"
    gateway.cancel_invoice.assert_not_called()  # накладная отменена ещё при отмене заказа


def test_refund_before_dispatch_cancels_order(db, gateway):
    _, order, tx = _paid_order(db, status="dispatch_queued")

    _refund(db, tx)

    assert order.status == "cancelled" and tx.status == TxStatus.REFUNDED
    gateway.cancel_invoice.assert_not_called()  # накладной ещё нет


def test_refund_after_dispatch_cancels_waybill_first(db, gateway):
    _, order, tx = _paid_order(db, status="sent_to_carrier", waybill=True)

    _refund(db, tx)

    gateway.cancel_invoice.assert_called_once()
    assert gateway.cancel_invoice.call_args.args[1] == f"666-0017870-{order.id:08d}"
    assert order.status == "cancelled" and tx.status == TxStatus.REFUNDED


def test_carrier_refusal_blocks_refund(db, gateway):
    gateway.cancel_invoice.return_value = False
    _, order, tx = _paid_order(db, status="sent_to_carrier", waybill=True)

    with pytest.raises(ValidationError, match="Перевозчик не отменил накладную"):
        _refund(db, tx)
    assert order.status == "sent_to_carrier" and tx.status == TxStatus.PAID


def test_carrier_without_cancel_api_blocks_refund(db, gateway):
    _, order, tx = _paid_order(db, status="sent_to_carrier", carrier="azimuth", waybill=True)

    with pytest.raises(ValidationError, match="нет API отмены"):
        _refund(db, tx)
    gateway.cancel_invoice.assert_not_called()
    assert order.status == "sent_to_carrier" and tx.status == TxStatus.PAID


def test_delivered_order_still_needs_return_flow(db, gateway):
    _, order, tx = _paid_order(db, status="delivered", waybill=True)

    with pytest.raises(ValidationError, match="Нельзя отменить возвратом"):
        _refund(db, tx)
    assert tx.status == TxStatus.PAID
