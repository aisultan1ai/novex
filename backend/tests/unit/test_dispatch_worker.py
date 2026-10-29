"""DispatchWorker._process_job — duplicate-waybill protection (audit 2026-10-04, T2).

The carrier is always mocked: `_dispatch_to_carrier` is patched, so no request
leaves the process. The DB session is a MagicMock; we assert on the job/order
objects and on how many times the carrier was asked for a waybill.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import app.modules.dispatch.service as svc
from app.modules.dispatch.models import DispatchJob, DispatchJobStatus
from app.modules.orders.models import OrderDraft


def _make_job(attempts: int = 0, max_attempts: int = 3) -> SimpleNamespace:
    # attempts is what the DB holds *after* the claim UPDATE increments it.
    return SimpleNamespace(
        id=10, order_id=42, status=DispatchJobStatus.QUEUED,
        attempts=attempts + 1, max_attempts=max_attempts,
        last_error=None, next_retry_at=None, completed_at=None,
    )


def _make_order(status: str = "dispatch_queued") -> SimpleNamespace:
    return SimpleNamespace(
        id=42, user_id=7, status=status, carrier_code_snapshot="cse",
        pickup_requested=False, pickup_scheduled_azimuth_id=None,
        dispatch_error=None,
    )


def _make_db(job, order, *, claim_ok: bool = True) -> MagicMock:
    db = MagicMock()
    db.execute.return_value.scalar.return_value = job.id if claim_ok else None

    def _get(cls, ident, **kwargs):
        if cls is OrderDraft:
            return order
        if cls is DispatchJob:
            return job
        return None

    db.get.side_effect = _get
    return db


@pytest.fixture
def shipment():
    return SimpleNamespace(
        tracking_number="CSE-PUBLIC-1", carrier_tracking_number=None,
        carrier_barcode=None, status="pending",
    )


@pytest.fixture
def patched(monkeypatch, shipment):
    shipments_repo = MagicMock()
    shipments_repo.get_by_order_id.return_value = None  # no shipment before dispatch
    shipments_svc = MagicMock()

    def _create_for_order(db, *, order_draft_id, carrier_code):
        shipments_repo.get_by_order_id.return_value = shipment

    shipments_svc.create_for_order.side_effect = _create_for_order
    carrier = MagicMock(return_value=svc._DispatchOutcome(tracking_number="WB-1", barcode="BC-1"))

    monkeypatch.setattr(svc, "_shipments_repo", shipments_repo)
    monkeypatch.setattr(svc, "_shipments_svc", shipments_svc)
    monkeypatch.setattr(svc, "_notifications_svc", MagicMock())
    monkeypatch.setattr(svc.DispatchWorker, "_dispatch_to_carrier", lambda self, db, order: carrier(order))
    monkeypatch.setattr(svc, "_retry_delays_seconds", lambda: [60, 300, 900])
    staff_alert = MagicMock()
    monkeypatch.setattr(svc, "_notify_staff_dispatch_failed", staff_alert)
    return SimpleNamespace(
        carrier=carrier, shipments_repo=shipments_repo, shipments_svc=shipments_svc,
        staff_alert=staff_alert,
    )


def test_happy_path_dispatches_once(patched, shipment):
    job, order = _make_job(), _make_order()
    db = _make_db(job, order)

    svc.DispatchWorker()._process_job(db, job)

    assert patched.carrier.call_count == 1
    assert job.status == DispatchJobStatus.COMPLETED
    assert order.status == "sent_to_carrier"
    assert shipment.carrier_tracking_number == "WB-1"
    assert shipment.carrier_barcode == "BC-1"
    patched.staff_alert.assert_not_called()


def test_claim_is_committed_before_carrier_call(patched):
    job, order = _make_job(), _make_order()
    db = _make_db(job, order)
    commits_at_call: list[int] = []
    patched.carrier.side_effect = lambda o: (
        commits_at_call.append(db.commit.call_count)
        or svc._DispatchOutcome(tracking_number="WB-1", barcode=None)
    )

    svc.DispatchWorker()._process_job(db, job)

    assert commits_at_call == [1], "PROCESSING claim must be durable before the carrier call"


def test_order_is_locked_before_carrier_call(patched):
    job, order = _make_job(), _make_order()
    db = _make_db(job, order)

    svc.DispatchWorker()._process_job(db, job)

    order_gets = [c for c in db.get.call_args_list if c.args[0] is OrderDraft]
    assert order_gets[0].kwargs.get("with_for_update") is True


@pytest.mark.parametrize("status", ["cancelled", "sent_to_carrier", "dispatch_failed", "paid"])
def test_order_not_queued_skips_carrier(patched, status):
    job, order = _make_job(), _make_order(status=status)
    db = _make_db(job, order)

    svc.DispatchWorker()._process_job(db, job)

    patched.carrier.assert_not_called()
    assert job.status == DispatchJobStatus.CANCELLED
    assert order.status == status


def test_lost_claim_does_nothing(patched):
    job, order = _make_job(), _make_order()
    db = _make_db(job, order, claim_ok=False)

    svc.DispatchWorker()._process_job(db, job)

    patched.carrier.assert_not_called()
    assert order.status == "dispatch_queued"


def test_existing_waybill_short_circuits(patched, shipment):
    shipment.carrier_tracking_number = "WB-OLD"
    shipment.carrier_barcode = "BC-OLD"
    patched.shipments_repo.get_by_order_id.return_value = shipment
    job, order = _make_job(), _make_order()
    db = _make_db(job, order)

    svc.DispatchWorker()._process_job(db, job)

    patched.carrier.assert_not_called()
    assert job.status == DispatchJobStatus.COMPLETED
    assert shipment.carrier_tracking_number == "WB-OLD"


def test_carrier_error_is_retried(patched):
    patched.carrier.side_effect = RuntimeError("CSE timeout")
    job, order = _make_job(attempts=0), _make_order()
    db = _make_db(job, order)

    svc.DispatchWorker()._process_job(db, job)

    assert job.status == DispatchJobStatus.QUEUED
    assert job.next_retry_at is not None
    assert order.status == "dispatch_queued"
    patched.staff_alert.assert_not_called()


def test_carrier_error_on_last_attempt_fails_order(patched):
    patched.carrier.side_effect = RuntimeError("CSE timeout")
    job, order = _make_job(attempts=2), _make_order()
    db = _make_db(job, order)

    svc.DispatchWorker()._process_job(db, job)

    assert job.status == DispatchJobStatus.FAILED
    assert order.status == "dispatch_failed"
    assert order.dispatch_error == "CSE timeout"
    patched.staff_alert.assert_called_once()


def test_auth_error_is_not_retried_and_fails_order(patched):
    patched.carrier.side_effect = RuntimeError("Неверный логин или пароль")
    job, order = _make_job(attempts=0), _make_order()
    db = _make_db(job, order)

    svc.DispatchWorker()._process_job(db, job)

    assert job.status == DispatchJobStatus.FAILED
    assert order.status == "dispatch_failed"


def test_failure_after_waybill_is_not_retried(patched, shipment):
    """Waybill created, then persisting fails → no retry, waybill kept, manual review."""
    calls = {"n": 0}

    def _create_for_order(db, *, order_draft_id, carrier_code):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("db hiccup")
        patched.shipments_repo.get_by_order_id.return_value = shipment

    patched.shipments_svc.create_for_order.side_effect = _create_for_order
    job, order = _make_job(attempts=0), _make_order()
    db = _make_db(job, order)

    svc.DispatchWorker()._process_job(db, job)

    assert patched.carrier.call_count == 1
    assert job.status == DispatchJobStatus.FAILED, "must not go back to QUEUED"
    assert "WB-1" in job.last_error
    assert shipment.carrier_tracking_number == "WB-1", "waybill must be stored for the idempotency guard"
    assert order.status == "dispatch_failed"
    assert "WB-1" in order.dispatch_error
    patched.staff_alert.assert_called_once()


def test_notification_failure_does_not_undo_dispatch(patched, monkeypatch):
    notifications = MagicMock()
    notifications.notify_order_status.side_effect = RuntimeError("smtp down")
    monkeypatch.setattr(svc, "_notifications_svc", notifications)
    job, order = _make_job(), _make_order()
    db = _make_db(job, order)

    svc.DispatchWorker()._process_job(db, job)

    assert job.status == DispatchJobStatus.COMPLETED
    assert order.status == "sent_to_carrier"


def test_pdf_is_fetched_only_after_waybill_is_committed(patched, shipment, monkeypatch):
    """CSE: PDF скачивается после commit номера — сбой печати не ведёт к повторной отправке."""
    job, order = _make_job(), _make_order()
    db = _make_db(job, order)
    patched.carrier.return_value = svc._DispatchOutcome(tracking_number="WB-1", barcode="WB-1", fetch_pdf=True)
    events: list[str] = []
    db.commit.side_effect = lambda: events.append("commit")
    monkeypatch.setattr(
        svc.DispatchWorker, "_fetch_waybill_pdf",
        lambda self, db, order, number: events.append(f"pdf:{number}"),
    )

    svc.DispatchWorker()._process_job(db, job)

    assert job.status == DispatchJobStatus.COMPLETED and order.status == "sent_to_carrier"
    assert "pdf:WB-1" in events
    assert events.index("pdf:WB-1") > events.index("commit", 1)  # после commit отправки
