"""Customer cancels an UNPAID order (audit 2026-10-08).

A customer who reached «Оплатить» can change their mind: before any payment the
order is cancelled immediately — no carrier call, no admin request, no refund.
Once a proof is uploaded (payment_under_review) it stays an operator decision.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import app.modules.cancellations.service as svc
from app.core.exceptions import ValidationError

UNPAID = ["shipment_details_completed", "ready_for_checkout", "awaiting_payment", "payment_rejected"]


def _order(status: str):
    return SimpleNamespace(id=42, user_id=7, status=status, carrier_code_snapshot="cse", batch_id=None)


def _service(monkeypatch):
    s = svc.CancellationRequestsService()
    s.repo = MagicMock()
    s._finalize_cancellation = MagicMock()
    s._try_api_cancel = MagicMock()
    s._create_request_and_notify = MagicMock()
    return s


def _db(order, open_txs=()):
    db = MagicMock()
    db.get.return_value = order
    db.scalars.return_value.all.return_value = list(open_txs)
    return db


@pytest.mark.parametrize("status", UNPAID)
def test_unpaid_order_is_cancelled_immediately(monkeypatch, status):
    s = _service(monkeypatch)
    db = _db(_order(status))

    outcome = s.request_cancellation(db, user_id=7, order_id=42, reason="Ошибся в адресе")

    assert outcome.kind == "cancelled" and outcome.request is None
    s._finalize_cancellation.assert_called_once()
    assert s._finalize_cancellation.call_args.kwargs["notify_admins"] is False
    s._try_api_cancel.assert_not_called()          # carrier is never contacted
    s._create_request_and_notify.assert_not_called()  # no admin request
    db.commit.assert_called_once()


def test_open_payment_transactions_are_closed(monkeypatch):
    from app.modules.payments.transaction_models import TxStatus

    s = _service(monkeypatch)
    tx = SimpleNamespace(id=5, status=TxStatus.AWAITING_PAYMENT)
    db = _db(_order("awaiting_payment"), open_txs=[tx])

    s.request_cancellation(db, user_id=7, order_id=42, reason="Передумал")

    assert tx.status == TxStatus.CANCELLED
    db.add.assert_called_once()  # PaymentStatusHistory row


def test_payment_under_review_is_not_self_service(monkeypatch):
    s = _service(monkeypatch)
    db = _db(_order("payment_under_review"))

    with pytest.raises(ValidationError, match="на проверке"):
        s.request_cancellation(db, user_id=7, order_id=42, reason="Передумал")

    s._finalize_cancellation.assert_not_called()


def test_error_for_other_statuses_hides_internal_status_code(monkeypatch):
    s = _service(monkeypatch)
    db = _db(_order("delivered"))

    with pytest.raises(ValidationError) as exc:
        s.request_cancellation(db, user_id=7, order_id=42, reason="Передумал")

    assert "delivered" not in str(exc.value)


def test_finalize_skips_admin_notifications_when_asked(monkeypatch):
    monkeypatch.setattr(svc, "CommissionsService", MagicMock())
    s = svc.CancellationRequestsService()
    order = _order("awaiting_payment")
    db = MagicMock()
    db.scalars.return_value.all.return_value = []

    s._finalize_cancellation(
        db, order=order, request=None, reason="Передумал", actor_user_id=7,
        source="customer_cancel_unpaid", notify_admins=False,
    )

    assert order.status == "cancelled"
    db.execute.assert_not_called()   # no admin in-app notification insert
