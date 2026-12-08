"""Оплата переводом: повторный запуск для заказа, который уже ждёт оплату, без активной транзакции."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.modules.dispatch.models import OrderStatusHistory
from app.modules.payments import payment_service
from app.modules.payments.payment_service import PaymentService
from app.modules.payments.transaction_models import PaymentTransaction


def _order(status: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=7,
        status=status,
        price_snapshot=3760,
        currency_snapshot="KZT",
        from_city_snapshot="Алматы",
        to_city_snapshot="Астана",
    )


@pytest.fixture
def db(monkeypatch) -> MagicMock:
    provider = MagicMock()
    provider.initiate_payment.return_value = SimpleNamespace(payment_reference="NVX-7")
    monkeypatch.setattr(payment_service, "_get_manual_provider", lambda _db: provider)
    session = MagicMock()
    session.scalar.return_value = None  # активной транзакции нет
    return session


def _added(db: MagicMock) -> list[object]:
    return [call.args[0] for call in db.add.call_args_list]


def test_awaiting_payment_without_active_tx_creates_new_tx(db):
    order = _order("awaiting_payment")

    tx = PaymentService().initiate_bank_transfer(db, order=order, user_id=12)

    assert isinstance(tx, PaymentTransaction)
    assert order.status == "awaiting_payment"
    assert not any(isinstance(obj, OrderStatusHistory) for obj in _added(db))
    db.commit.assert_called_once()


def test_ready_for_checkout_moves_to_awaiting_payment(db):
    order = _order("ready_for_checkout")

    PaymentService().initiate_bank_transfer(db, order=order, user_id=12)

    assert order.status == "awaiting_payment"
    history = [obj for obj in _added(db) if isinstance(obj, OrderStatusHistory)]
    assert len(history) == 1
    assert history[0].old_status == "ready_for_checkout"
