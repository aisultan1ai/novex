"""T8.8: один забор CSE на пакет «Несколько отправлений».

Перевозчик не вызывается: carrier-gateway подменён, справочник городов CSE
тоже. Общий заказ создаётся в отдельной сессии — в тестах она работает на том
же соединении (SAVEPOINT), чтобы видеть тестовые данные.
"""
# ruff: noqa: F811 — фикстура db импортирована из test_batches и приходит параметром

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationError
from app.modules.batches import pickup
from app.modules.cancellations.models import CancellationRequest
from app.modules.cancellations.service import CancellationRequestsService
from app.modules.carriers.api_credentials import CarrierAPICredentialsRepository
from app.modules.carriers.models import Carrier
from app.modules.dispatch.service import DispatchWorker
from app.modules.orders.service import OrdersService
from app.modules.shipments.models import Shipment
from tests.integration.conftest import skip_no_db
from tests.integration.test_batches import (  # noqa: F401 — фикстуры
    _REAL_PERSIST_RECALC,
    _bank_details,
    _offline,
    _quote,
    _request,
    _user,
    db,
    svc,
)

pytestmark = skip_no_db

PARENT = "666-0000071340"


@pytest.fixture
def gateway():
    gw = MagicMock()
    gw.create_pickup_group.return_value = PARENT
    gw.find_invoice.return_value = None
    gw.create_invoice.side_effect = lambda code, data, creds: SimpleNamespace(
        waybill_number=f"666-0017870-{data['order_id']:08d}", carrier_invoice_id=None, waybill_pdf_bytes=None,
    )
    gw.cancel_invoice.return_value = True
    creds = SimpleNamespace(api_url="http://cse.invalid", api_token="t", is_active=True,
                            extra_config={"login": "u", "password": "p"})
    with (
        patch("app.modules.dispatch.service.get_gateway_client", return_value=gw),
        patch("app.core.carrier_gateway_client.get_gateway_client", return_value=gw),
        patch.object(CarrierAPICredentialsRepository, "get_by_carrier_code", return_value=creds),
        patch("app.modules.carriers.cse_geography.get_city_guid", return_value="geo-guid"),
        patch.object(CancellationRequestsService, "_post_commit_notify_customer"),
        patch.object(CancellationRequestsService, "_notify_on_creation"),
    ):
        yield gw


@pytest.fixture(autouse=True)
def _side_session_on_test_connection(db):
    with patch.object(pickup, "_new_session",
                      lambda: Session(bind=db.connection(), join_transaction_mode="create_savepoint")):
        yield


def _cse(db, *, enabled: bool) -> Carrier:
    carrier = db.scalar(select(Carrier).where(Carrier.code == "cse"))
    if carrier is None:
        carrier = Carrier(code="cse", name="CSE")
        db.add(carrier)
    carrier.batch_single_pickup = enabled
    db.flush()
    return carrier


def _cse_batch(db, n=2):
    """Пакет из n CSE-заказов, оплачен и стоит в очереди на отправку."""
    user = _user(db)
    rows = [_quote(db, price="5000.00", carrier="cse", to_city=f"Город {i}") for i in range(n)]

    def fake_cse(self, _db, order_draft, **kw):
        return Decimal("4600.00"), Decimal("5000.00"), "KZT"

    with (
        patch.object(OrdersService, "_persist_recalc", _REAL_PERSIST_RECALC),
        patch.object(OrdersService, "_run_cse_recalc", fake_cse),
    ):
        batch = svc.create(db, user_id=user.id, req=_request(rows))
    orders = svc.orders(db, batch.id)
    for o in orders:
        o.status = "dispatch_queued"
    db.flush()
    return user, batch, orders


def _sent(db, orders, batch):
    """Как после отправки в общем заказе: у каждого накладная, пакет — active."""
    for o in orders:
        o.status = "sent_to_carrier"
        db.add(Shipment(order_draft_id=o.id, tracking_number=f"NVX-T-{o.id}",
                        carrier_tracking_number=f"666-0017870-{o.id:08d}"))
    batch.carrier_pickup_number = PARENT
    batch.carrier_pickup_status = pickup.PICKUP_ACTIVE
    db.flush()


# ── Отправка ─────────────────────────────────────────────────────────────────


def test_off_by_default_orders_go_one_by_one(db, gateway):
    _cse(db, enabled=False)
    _, batch, orders = _cse_batch(db)
    for o in orders:
        DispatchWorker()._dispatch_to_carrier(db, o)
    gateway.create_pickup_group.assert_not_called()
    assert all("parent_order_number" not in c.args[1] for c in gateway.create_invoice.call_args_list)
    assert batch.carrier_pickup_status is None


def test_one_pickup_order_for_the_whole_batch(db, gateway):
    _cse(db, enabled=True)
    _, batch, orders = _cse_batch(db, n=3)
    for o in orders:
        DispatchWorker()._dispatch_to_carrier(db, o)

    gateway.create_pickup_group.assert_called_once()
    code, group, _creds = gateway.create_pickup_group.call_args.args
    assert code == "cse"
    assert group["places"] == 3 and group["weight_kg"] == pytest.approx(6.0)
    assert group["sender"]["geography_guid"] == "geo-guid"
    assert group["take_date"] < group["take_date_of"]
    parents = [c.args[1].get("parent_order_number") for c in gateway.create_invoice.call_args_list]
    assert parents == [PARENT] * 3
    db.refresh(batch)
    assert (batch.carrier_pickup_status, batch.carrier_pickup_number) == ("active", PARENT)


def test_pickup_order_failure_falls_back_to_separate_waybills(db, gateway):
    _cse(db, enabled=True)
    gateway.create_pickup_group.side_effect = RuntimeError("CSE SaveDocuments HTTP 502")
    _, batch, orders = _cse_batch(db)
    for o in orders:
        DispatchWorker()._dispatch_to_carrier(db, o)

    gateway.create_pickup_group.assert_called_once()  # не повторяем для каждого заказа
    assert all("parent_order_number" not in c.args[1] for c in gateway.create_invoice.call_args_list)
    db.refresh(batch)
    assert batch.carrier_pickup_status == "failed" and "502" in batch.carrier_pickup_error


def test_skipped_when_part_of_batch_already_sent_separately(db, gateway):
    _cse(db, enabled=True)
    _, batch, orders = _cse_batch(db, n=3)
    db.add(Shipment(order_draft_id=orders[0].id, tracking_number=f"NVX-T-{orders[0].id}",
                    carrier_tracking_number="666-0017870-00000001"))
    orders[0].status = "sent_to_carrier"
    db.flush()
    DispatchWorker()._dispatch_to_carrier(db, orders[1])
    gateway.create_pickup_group.assert_not_called()
    db.refresh(batch)
    assert batch.carrier_pickup_status == "skipped"


def test_cancelled_pickup_blocks_dispatch(db, gateway):
    _cse(db, enabled=True)
    _, batch, orders = _cse_batch(db)
    batch.carrier_pickup_status = pickup.PICKUP_CANCELLED
    db.flush()
    with pytest.raises(RuntimeError, match="Общий забор пакета"):
        DispatchWorker()._dispatch_to_carrier(db, orders[0])
    gateway.create_invoice.assert_not_called()


# ── Отмена ───────────────────────────────────────────────────────────────────


def test_cancel_one_order_cancels_whole_pickup(db, gateway):
    _cse(db, enabled=True)
    user, batch, orders = _cse_batch(db, n=3)
    _sent(db, orders, batch)

    out = CancellationRequestsService().request_cancellation(
        db, user_id=user.id, order_id=orders[1].id, reason="Передумал отправлять",
    )

    assert out.kind == "cancelled"
    # У CSE отменён общий заказ, а не накладная (её отдельно не отменить).
    gateway.cancel_invoice.assert_called_once()
    assert gateway.cancel_invoice.call_args.args[1] == PARENT
    for o in orders:
        db.refresh(o)
    assert [o.status for o in orders] == ["cancelled"] * 3
    db.refresh(batch)
    assert batch.carrier_pickup_status == "cancelled"


def test_carrier_refusal_keeps_package_and_creates_request(db, gateway):
    _cse(db, enabled=True)
    gateway.cancel_invoice.return_value = False  # например, курьер уже забрал
    user, batch, orders = _cse_batch(db)
    _sent(db, orders, batch)

    out = CancellationRequestsService().request_cancellation(
        db, user_id=user.id, order_id=orders[0].id, reason="Передумал отправлять",
    )
    assert out.kind == "requested"
    assert [o.status for o in orders] == ["sent_to_carrier"] * 2
    assert db.scalar(select(CancellationRequest).where(CancellationRequest.order_draft_id == orders[0].id))
    assert batch.carrier_pickup_status == "active"


def test_admin_approval_also_cancels_whole_pickup(db, gateway):
    _cse(db, enabled=True)
    gateway.cancel_invoice.return_value = False
    user, batch, orders = _cse_batch(db)
    _sent(db, orders, batch)
    svc_c = CancellationRequestsService()
    svc_c.request_cancellation(db, user_id=user.id, order_id=orders[0].id, reason="Передумал отправлять")
    req = db.scalar(select(CancellationRequest).where(CancellationRequest.order_draft_id == orders[0].id))
    admin = _user(db)

    svc_c.approve_by_admin(db, request_id=req.id, admin_id=admin.id, comment="Отменили у CSE вручную")

    for o in orders:
        db.refresh(o)
    assert [o.status for o in orders] == ["cancelled"] * 2


def test_single_cse_order_cancel_is_unchanged(db, gateway):
    """Без общего забора отменяется только сама накладная."""
    _cse(db, enabled=False)
    user, batch, orders = _cse_batch(db)
    for o in orders:
        o.status = "sent_to_carrier"
        db.add(Shipment(order_draft_id=o.id, tracking_number=f"NVX-T-{o.id}",
                        carrier_tracking_number=f"666-0017870-{o.id:08d}"))
    db.flush()

    CancellationRequestsService().request_cancellation(
        db, user_id=user.id, order_id=orders[0].id, reason="Передумал отправлять",
    )
    assert gateway.cancel_invoice.call_args.args[1] == f"666-0017870-{orders[0].id:08d}"
    db.refresh(orders[1])
    assert orders[1].status == "sent_to_carrier"


def test_reschedule_pickup_blocked_inside_group(db, gateway):
    from datetime import date, timedelta

    from app.modules.orders.schemas import ReschedulePickupRequest

    _cse(db, enabled=True)
    user, batch, orders = _cse_batch(db)
    _sent(db, orders, batch)
    with pytest.raises(ValidationError, match="общим забором"):
        OrdersService().reschedule_pickup(
            db, user_id=user.id, draft_id=orders[0].id,
            payload=ReschedulePickupRequest(
                pickup_date=date.today() + timedelta(days=1), pickup_time_slot="10:00-14:00",
            ),
        )


# ── Админка ──────────────────────────────────────────────────────────────────


def test_toggle_only_for_supported_carriers(db):
    from fastapi import HTTPException

    from app.api.v1.admin_carriers import CarrierUpdate, update_carrier

    other = Carrier(code="exline-t88", name="Exline")
    db.add(other)
    db.flush()
    with pytest.raises(HTTPException) as exc:
        update_carrier(other.id, CarrierUpdate(batch_single_pickup=True), db=db, _=None)
    assert exc.value.status_code == 422

    cse = _cse(db, enabled=False)
    out = update_carrier(cse.id, CarrierUpdate(batch_single_pickup=True), db=db, _=None)
    assert out["batch_single_pickup"] is True and out["batch_single_pickup_supported"] is True


def test_order_detail_lists_orders_cancelled_together(db, gateway):
    _cse(db, enabled=True)
    user, batch, orders = _cse_batch(db, n=3)
    _sent(db, orders, batch)
    detail = OrdersService().get_order_draft(db, user_id=user.id, draft_id=orders[0].id)
    assert detail.group_pickup_order_ids == [orders[1].id, orders[2].id]

    batch.carrier_pickup_status = pickup.PICKUP_FAILED
    db.flush()
    assert OrdersService().get_order_draft(db, user_id=user.id, draft_id=orders[0].id).group_pickup_order_ids == []
