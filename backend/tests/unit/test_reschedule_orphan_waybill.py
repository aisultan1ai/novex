"""Pickup reschedule — flag the old waybill when its cancel fails (audit 2026-10-04, T3).

The carrier gateway is mocked; nothing is sent to a carrier.
"""
from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import app.core.carrier_gateway_client as gateway_module
import app.core.streams as streams_module
import app.modules.carriers.creds_cache as creds_module
import app.modules.dispatch.service as dispatch_module
import app.modules.orders.service as orders_module
from app.modules.orders.schemas import ReschedulePickupRequest
from app.modules.orders.service import OrdersService


@pytest.fixture
def order():
    return SimpleNamespace(
        id=42, user_id=7, status="sent_to_carrier", carrier_code_snapshot="cse",
        pickup_requested=True, pickup_date=None, pickup_time_slot=None,
        pickup_error=None, orphan_waybill_number=None, batch_id=None,
    )


@pytest.fixture
def shipment():
    return SimpleNamespace(
        tracking_number="CSE-PUB-1", carrier_tracking_number="WB-OLD",
        carrier_barcode="WB-OLD", status="dispatched",
    )


@pytest.fixture
def service(monkeypatch, order):
    svc = OrdersService()
    svc.repository = MagicMock()
    svc.repository.get_order_draft_by_id.return_value = order
    monkeypatch.setattr(svc, "_build_order_draft_response", lambda o, tracking_number=None: MagicMock())
    monkeypatch.setattr(creds_module, "get_creds", lambda db, code: {})
    monkeypatch.setattr(dispatch_module, "create_dispatch_job", MagicMock(return_value=SimpleNamespace(id=1)))
    monkeypatch.setattr(streams_module, "publish", MagicMock())
    monkeypatch.setattr(orders_module, "ReschedulePickupResponse", MagicMock())
    return svc


def _payload():
    return ReschedulePickupRequest(
        pickup_date=date.today() + timedelta(days=1), pickup_time_slot="10:00-14:00",
    )


def _db(shipment):
    db = MagicMock()
    db.scalar.return_value = shipment
    return db


def test_failed_cancel_flags_orphan_waybill(service, monkeypatch, order, shipment):
    gateway = MagicMock()
    gateway.cancel_invoice.side_effect = RuntimeError("CSE: document is being processed")
    monkeypatch.setattr(gateway_module, "get_gateway_client", lambda: gateway)

    service.reschedule_pickup(_db(shipment), user_id=7, draft_id=42, payload=_payload())

    assert order.orphan_waybill_number == "WB-OLD"
    assert shipment.carrier_tracking_number is None  # re-dispatch still happens


def test_second_failure_keeps_both_waybills(service, monkeypatch, order, shipment):
    order.orphan_waybill_number = "WB-OLDER"
    gateway = MagicMock()
    gateway.cancel_invoice.side_effect = RuntimeError("boom")
    monkeypatch.setattr(gateway_module, "get_gateway_client", lambda: gateway)

    service.reschedule_pickup(_db(shipment), user_id=7, draft_id=42, payload=_payload())

    assert order.orphan_waybill_number == "WB-OLDER, WB-OLD"


def test_successful_cancel_does_not_flag(service, monkeypatch, order, shipment):
    gateway = MagicMock()
    gateway.cancel_invoice.return_value = True
    monkeypatch.setattr(gateway_module, "get_gateway_client", lambda: gateway)

    service.reschedule_pickup(_db(shipment), user_id=7, draft_id=42, payload=_payload())

    gateway.cancel_invoice.assert_called_once()
    assert order.orphan_waybill_number is None
