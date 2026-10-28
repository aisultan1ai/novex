"""Клиенты по договору: оплата заказа по договору, отмена, закрытие долга, выгрузка."""

from __future__ import annotations

import io
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.core.exceptions import ConflictError, ValidationError
from app.modules.contracts.models import (
    CHARGE_CANCELLED,
    CHARGE_PAID,
    CHARGE_REFUND_PENDING,
    CHARGE_UNPAID,
    ContractCharge,
    CustomerContract,
)
from app.modules.contracts.service import ChargeFilter, ContractInput, ContractsService
from app.modules.dispatch.models import DispatchJob
from app.modules.identity.models import CustomerProfile, Role, RoleCode, User
from app.modules.orders.models import OrderDraft
from app.modules.payments.transaction_models import (
    PaymentTransaction,
    TxMethod,
    TxProvider,
    TxStatus,
)
from app.modules.quotes.models import QuoteSession, RateQuote
from app.modules.shipments.models import Shipment
from tests.integration.conftest import skip_no_db

pytestmark = skip_no_db

svc = ContractsService()


@pytest.fixture(autouse=True)
def _no_side_effects():
    """Уведомления (email-очередь) не нужны; во внешний мир ничего не уходит."""
    with patch("app.modules.payments.payment_service._notifications_svc.notify_order_status"):
        yield


def _role(db, code: RoleCode) -> Role:
    role = db.scalar(select(Role).where(Role.code == code))
    if role is None:
        role = Role(code=code, name=code.value)
        db.add(role)
        db.flush()
    return role


_seq = iter(range(1, 10_000))


def _customer(db, *, company: str = "ТОО Тест") -> User:
    n = next(_seq)
    user = User(email=f"contract-{n}@example.com", password_hash="x", role_id=_role(db, RoleCode.CUSTOMER).id)
    db.add(user)
    db.flush()
    db.add(CustomerProfile(user_id=user.id, customer_type="company", company_name=company))
    db.flush()
    return user


def _admin(db) -> User:
    n = next(_seq)
    user = User(email=f"admin-{n}@example.com", password_hash="x", role_id=_role(db, RoleCode.ADMIN).id)
    db.add(user)
    db.flush()
    return user


def _order(db, user: User, *, status: str = "ready_for_checkout", price: str = "5000.00") -> OrderDraft:
    qs = QuoteSession(
        from_country="KZ", from_city="Алматы", to_country="KZ", to_city="Астана", shipment_type="parcel",
        weight_kg=Decimal("1"), quantity=1, width_cm=Decimal("10"), height_cm=Decimal("10"), depth_cm=Decimal("10"),
    )
    db.add(qs)
    db.flush()
    rate = RateQuote(
        quote_session_id=qs.id, carrier_code="exline", carrier_name="Exline", tariff_name="Стандарт",
        price=Decimal(price), currency="KZT", eta_days_min=1, eta_days_max=2,
    )
    db.add(rate)
    db.flush()
    order = OrderDraft(
        user_id=user.id, quote_session_id=qs.id, selected_rate_quote_id=rate.id, status=status,
        carrier_code_snapshot="exline", carrier_name_snapshot="Exline", tariff_name_snapshot="Стандарт",
        price_snapshot=Decimal(price), carrier_price_snapshot=Decimal(price) - Decimal("500"),
        markup_amount_snapshot=Decimal("500"), currency_snapshot="KZT",
        eta_days_min_snapshot=1, eta_days_max_snapshot=2,
        from_country_snapshot="KZ", from_city_snapshot="Алматы",
        to_country_snapshot="KZ", to_city_snapshot="Астана", shipment_type_snapshot="parcel",
    )
    db.add(order)
    db.flush()
    return order


def _contract(db, user: User, **kw) -> CustomerContract:
    data = ContractInput(contract_number=kw.pop("number", "Д-1"), contract_date=date(2026, 1, 1), **kw)
    contract, _ = svc.upsert_contract(db, user_id=user.id, data=data, admin_id=_admin(db).id)
    return contract


# ── Оплата по договору ───────────────────────────────────────────────────────


def test_pay_by_contract_marks_paid_queues_dispatch_and_creates_charge(db):
    user = _customer(db)
    _contract(db, user)
    order = _order(db, user)

    paid, job = svc.pay_by_contract(db, user_id=user.id, order_id=order.id)

    # paid → сразу в очередь отправки (как после одобрения чека).
    assert paid.status == "dispatch_queued"
    from app.modules.dispatch.models import OrderStatusHistory
    history = db.scalars(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id).order_by(OrderStatusHistory.id)
    ).all()
    assert [(h.new_status, h.source) for h in history][:1] == [("paid", "contract")]
    assert db.get(DispatchJob, job.id) is not None
    assert db.scalar(select(Shipment).where(Shipment.order_draft_id == order.id)) is not None
    charge = db.scalar(select(ContractCharge).where(ContractCharge.order_id == order.id))
    assert charge.status == CHARGE_UNPAID and charge.amount == Decimal("5000.00")
    assert svc.debt(db, user.id) == (Decimal("5000.00"), 1)


@pytest.mark.parametrize(
    "contract_kw",
    [None, {"status": "suspended"}, {"valid_until": date.today() - timedelta(days=1)}],
    ids=["no-contract", "suspended", "expired"],
)
def test_pay_by_contract_requires_usable_contract(db, contract_kw):
    user = _customer(db)
    if contract_kw is not None:
        _contract(db, user, **contract_kw)
    order = _order(db, user)
    with pytest.raises(ValidationError, match="нет действующего договора"):
        svc.pay_by_contract(db, user_id=user.id, order_id=order.id)
    assert db.get(OrderDraft, order.id).status == "ready_for_checkout"


def test_pay_by_contract_cancels_open_bank_transfer(db):
    user = _customer(db)
    _contract(db, user)
    order = _order(db, user, status="awaiting_payment")
    tx = PaymentTransaction(
        order_id=order.id, provider=TxProvider.MANUAL_BANK_TRANSFER, method=TxMethod.BANK_TRANSFER,
        amount=order.price_snapshot, currency="KZT", status=TxStatus.AWAITING_PAYMENT,
    )
    db.add(tx)
    db.flush()

    svc.pay_by_contract(db, user_id=user.id, order_id=order.id)

    db.refresh(tx)
    assert tx.status == TxStatus.CANCELLED


def test_pay_by_contract_rejected_while_receipt_under_review(db):
    user = _customer(db)
    _contract(db, user)
    order = _order(db, user, status="payment_under_review")
    with pytest.raises(ValidationError, match="нельзя оформить по договору"):
        svc.pay_by_contract(db, user_id=user.id, order_id=order.id)


def test_pay_by_contract_twice_conflicts(db):
    user = _customer(db)
    _contract(db, user)
    order = _order(db, user)
    svc.pay_by_contract(db, user_id=user.id, order_id=order.id)
    with pytest.raises(ConflictError):
        svc.pay_by_contract(db, user_id=user.id, order_id=order.id)


def test_other_users_order_is_not_found(db):
    owner, other = _customer(db), _customer(db)
    _contract(db, other)
    order = _order(db, owner)
    from app.core.exceptions import NotFoundError
    with pytest.raises(NotFoundError):
        svc.pay_by_contract(db, user_id=other.id, order_id=order.id)


def test_global_status_machine_not_widened():
    """Ручная смена статуса в админке не должна уметь ready_for_checkout → paid."""
    from app.common.status_machine import can_transition
    for status in ("ready_for_checkout", "awaiting_payment"):
        assert not can_transition(status, "paid")


# ── Отмена заказа ────────────────────────────────────────────────────────────


def test_cancellation_voids_unpaid_charge_and_flags_paid_one(db):
    from app.modules.cancellations.service import CancellationRequestsService

    user = _customer(db)
    _contract(db, user)
    o1, o2 = _order(db, user), _order(db, user)
    svc.pay_by_contract(db, user_id=user.id, order_id=o1.id)
    svc.pay_by_contract(db, user_id=user.id, order_id=o2.id)
    c2 = db.scalar(select(ContractCharge).where(ContractCharge.order_id == o2.id))
    svc.settle(db, user_id=user.id, charge_ids=[c2.id], paid_on=date.today(), admin_id=_admin(db).id)

    cs = CancellationRequestsService()
    for o in (o1, o2):
        cs._finalize_cancellation(
            db, order=db.get(OrderDraft, o.id), request=None, reason="тест",
            actor_user_id=user.id, source="admin", notify_admins=False,
        )
    db.flush()

    statuses = {
        c.order_id: c.status
        for c in db.scalars(select(ContractCharge).where(ContractCharge.user_id == user.id))
    }
    assert statuses == {o1.id: CHARGE_CANCELLED, o2.id: CHARGE_REFUND_PENDING}


# ── Закрытие долга пачкой ────────────────────────────────────────────────────


def _two_charges(db):
    user = _customer(db)
    _contract(db, user)
    orders = [_order(db, user, price="3000.00"), _order(db, user, price="4500.50")]
    for o in orders:
        svc.pay_by_contract(db, user_id=user.id, order_id=o.id)
    charges = list(db.scalars(select(ContractCharge).where(ContractCharge.user_id == user.id)).all())
    return user, charges


def test_settle_marks_charges_paid_in_one_settlement(db):
    user, charges = _two_charges(db)
    s = svc.settle(
        db, user_id=user.id, charge_ids=[c.id for c in charges], paid_on=date(2026, 10, 1),
        admin_id=_admin(db).id, payment_reference="ПП-17",
    )
    assert s.total_amount == Decimal("7500.50") and s.charges_count == 2
    for c in charges:
        db.refresh(c)
        assert c.status == CHARGE_PAID and c.settlement_id == s.id
    assert svc.debt(db, user.id) == (Decimal("0"), 0)


def test_settle_rejects_foreign_or_already_paid_charges(db):
    user, charges = _two_charges(db)
    other, other_charges = _two_charges(db)
    admin_id = _admin(db).id
    with pytest.raises(ValidationError, match="другому клиенту"):
        svc.settle(db, user_id=user.id, charge_ids=[charges[0].id, other_charges[0].id],
                   paid_on=date.today(), admin_id=admin_id)
    svc.settle(db, user_id=user.id, charge_ids=[charges[0].id], paid_on=date.today(), admin_id=admin_id)
    with pytest.raises(ValidationError, match="только неоплаченные"):
        svc.settle(db, user_id=user.id, charge_ids=[charges[0].id], paid_on=date.today(), admin_id=admin_id)


def test_list_charges_totals_and_filters(db):
    user, charges = _two_charges(db)
    svc.settle(db, user_id=user.id, charge_ids=[charges[0].id], paid_on=date.today(), admin_id=_admin(db).id)
    items, total, totals = svc.list_charges(db, ChargeFilter(user_id=user.id))
    assert total == 2
    assert totals["unpaid"] + totals["paid"] == Decimal("7500.50")
    items, total, _ = svc.list_charges(db, ChargeFilter(user_id=user.id, status=CHARGE_UNPAID))
    assert total == 1
    future = date.today() + timedelta(days=5)
    _, total, _ = svc.list_charges(db, ChargeFilter(user_id=user.id, date_from=future))
    assert total == 0


# ── Админ API: выгрузка в Excel ──────────────────────────────────────────────


def test_admin_export_returns_xlsx_with_rows(db):
    from fastapi.testclient import TestClient
    from openpyxl import load_workbook

    from app.core.db import get_db
    from app.core.dependencies import get_current_user, require_admin_or_operator
    from app.main import app

    user, charges = _two_charges(db)
    admin = _admin(db)
    db.flush()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: admin
    app.dependency_overrides[require_admin_or_operator] = lambda: admin
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/admin/contracts/charges/export", params={"user_id": user.id})
            listing = client.get("/api/v1/admin/contracts/charges", params={"user_id": user.id}).json()
    finally:
        app.dependency_overrides.clear()

    assert r.status_code == 200, r.text
    ws = load_workbook(io.BytesIO(r.content)).active
    order_ids = {row[1] for row in ws.iter_rows(min_row=2, values_only=True) if isinstance(row[1], int)}
    assert order_ids == {c.order_id for c in charges}
    assert listing["total"] == 2 and listing["totals"]["unpaid"] == "7500.50"


# ── Регрессия: одобрение чека админом после выноса общего шага ───────────────


def test_admin_approve_still_marks_paid_and_queues_dispatch(db):
    from app.modules.dispatch.models import OrderStatusHistory
    from app.modules.payments.payment_service import PaymentService

    user = _customer(db)
    order = _order(db, user, status="payment_under_review")
    tx = PaymentTransaction(
        order_id=order.id, provider=TxProvider.MANUAL_BANK_TRANSFER, method=TxMethod.BANK_TRANSFER,
        amount=order.price_snapshot, currency="KZT", status=TxStatus.PAYMENT_UNDER_REVIEW,
    )
    db.add(tx)
    db.flush()
    admin = _admin(db)

    with patch("app.modules.payments.payment_service.stream_publish") as publish:
        PaymentService().admin_approve(db, payment_id=tx.id, admin_id=admin.id)

    assert db.get(OrderDraft, order.id).status == "dispatch_queued"
    first = db.scalars(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id).order_by(OrderStatusHistory.id)
    ).first()
    assert (first.new_status, first.source, first.changed_by_user_id) == ("paid", "admin", admin.id)
    assert db.scalar(select(ContractCharge).where(ContractCharge.order_id == order.id)) is None
    publish.assert_called_once()
