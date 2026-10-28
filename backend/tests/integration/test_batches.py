"""«Несколько отправлений»: пакетный расчёт, создание, оплата пакета, Excel.

Ни один тест не обращается к перевозчикам: расчёт у перевозчиков подменён,
пересчёт при оформлении для пакета выключен (и это проверяется).
"""

from __future__ import annotations

import asyncio
import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from app.core.exceptions import ValidationError
from app.modules.batches import excel
from app.modules.batches.models import OrderBatch
from app.modules.batches.schemas import BatchCreateRequest, BatchQuoteRequest
from app.modules.batches.service import BatchesService
from app.modules.carriers.tariff_engine import QuoteResult
from app.modules.contracts.models import ContractCharge, CustomerContract
from app.modules.identity.models import CustomerProfile, Role, RoleCode, User
from app.modules.notifications.models import Notification
from app.modules.orders.models import OrderDraft
from app.modules.payments.transaction_models import PaymentTransaction
from app.modules.quotes.models import QuoteSession, RateQuote
from tests.integration.conftest import TEST_DATABASE_URL, skip_no_db

pytestmark = skip_no_db

svc = BatchesService()

# Настоящий шаг пересчёта — до того, как автофикстура _offline его подменит.
from app.modules.orders.service import OrdersService as _OrdersService  # noqa: E402

_REAL_PERSIST_RECALC = _OrdersService._persist_recalc


@pytest.fixture
def db(db_engine):
    """Как общий db, но commit/rollback сервиса работают через SAVEPOINT —
    иначе rollback в сервисе откатывал бы всю тестовую транзакцию, чего в
    настоящей базе не бывает (пакет уже закоммичен до создания заказов)."""
    from sqlalchemy.orm import Session

    connection = db_engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False)
    yield session
    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture(autouse=True)
def _bank_details(db):
    """Реквизиты для оплаты переводом (в тестовой БД настроек нет)."""
    from app.modules.platform_settings.models import PlatformSetting

    for key, value in {"bank_recipient_name": "ТОО Тест", "bank_name": "Банк", "bank_iban": "KZ00TEST",
                       "bank_bin": "000000000000", "bank_knp": "859"}.items():
        if db.get(PlatformSetting, key) is None:
            db.add(PlatformSetting(key=key, value=value))
    db.flush()
    with (
        patch("app.modules.platform_settings.repository._cache_get", return_value=None),
        patch("app.modules.platform_settings.repository._cache_set"),
    ):
        yield


@pytest.fixture(autouse=True)
def _offline():
    """Никаких внешних вызовов: пересчёт у перевозчика и публикация в Redis
    падают тестом, если их кто-то вызовет."""
    def _boom(*a, **k):
        raise AssertionError("carrier recalc must not run for batch orders")

    with (
        patch("app.modules.orders.service.OrdersService._persist_recalc", side_effect=_boom),
        patch("app.modules.orders.service.OrdersService._run_cse_recalc", side_effect=_boom),
        patch("app.modules.payments.payment_service.stream_publish"),
        patch("app.modules.notifications.service.NotificationsService._send_order_email"),
    ):
        yield


_seq = iter(range(1, 100_000))


def _role(db, code: RoleCode) -> Role:
    role = db.scalar(select(Role).where(Role.code == code))
    if role is None:
        role = Role(code=code, name=code.value)
        db.add(role)
        db.flush()
    return role


def _user(db, code=RoleCode.CUSTOMER) -> User:
    u = User(email=f"batch-{next(_seq)}@example.com", password_hash="x", role_id=_role(db, code).id,
             email_verified_at=datetime.utcnow())
    db.add(u)
    db.flush()
    if code == RoleCode.CUSTOMER:
        db.add(CustomerProfile(user_id=u.id, customer_type="company", company_name="ТОО Пакет"))
        db.flush()
    return u


def _quote(db, *, to_city="Астана", weight="2", price="4000.00", carrier="exline") -> tuple[QuoteSession, RateQuote]:
    qs = QuoteSession(
        from_country="KZ", from_city="Алматы", to_country="KZ", to_city=to_city, shipment_type="parcel",
        weight_kg=Decimal(weight), quantity=1, width_cm=Decimal("20"), height_cm=Decimal("15"),
        depth_cm=Decimal("10"), public_token=secrets.token_urlsafe(16),
        expires_at=datetime.utcnow() + timedelta(hours=1),
    )
    db.add(qs)
    db.flush()
    rate = RateQuote(quote_session_id=qs.id, carrier_code=carrier, carrier_name=carrier.upper(), tariff_name="Стандарт",
                     price=Decimal(price), carrier_price=Decimal(price) - Decimal("400"),
                     markup_amount=Decimal("400"), currency="KZT", eta_days_min=2, eta_days_max=4)
    db.add(rate)
    db.flush()
    return qs, rate


def _party(city: str, name: str) -> dict:
    return {"full_name": name, "phone": "+77010000000", "tax_id": "123456789012", "country": "KZ",
            "city": city, "address_line1": "ул. Тестовая, 1"}


def _request(rows, *, weight_override=None, declared_value=None) -> BatchCreateRequest:
    return BatchCreateRequest.model_validate({
        "mode": "different",
        "sender": {**_party("Алматы", "ТОО Пакет"), "save_to_address_book": True},
        "pd_consent": True,
        "rows": [
            {
                "quote_session_id": qs.id, "public_token": qs.public_token, "rate_quote_id": rate.id,
                "recipient": _party(qs.to_city, f"Получатель {i}"),
                "package": {"description": "Документы", "quantity": 1,
                            "weight_kg": str(weight_override or qs.weight_kg),
                            "width_cm": "20", "height_cm": "15", "depth_cm": "10",
                            "declared_value": declared_value},
            }
            for i, (qs, rate) in enumerate(rows, start=1)
        ],
    })


def _batch(db, n=2):
    user = _user(db)
    rows = [_quote(db, price=f"{4000 + i * 1000}.00") for i in range(n)]
    batch = svc.create(db, user_id=user.id, req=_request(rows))
    return user, batch


# ── Создание ─────────────────────────────────────────────────────────────────


def test_create_batch_makes_ready_orders_without_carrier_recalc(db):
    from app.modules.address_book.models import AddressBookEntry

    user, batch = _batch(db, n=3)
    orders = svc.orders(db, batch.id)
    assert [o.status for o in orders] == ["ready_for_checkout"] * 3
    assert batch.total_amount == Decimal("4000.00") + Decimal("5000.00") + Decimal("6000.00")
    assert batch.orders_count == 3 and svc.state(orders) == "awaiting_checkout"
    assert all(len(o.parties) == 2 and len(o.packages) == 1 for o in orders)
    # Отправитель сохранён в адресную книгу один раз, а не на каждой строке.
    assert db.scalar(select(func.count()).select_from(AddressBookEntry).where(AddressBookEntry.user_id == user.id)) == 1


def test_create_rejects_changed_weight_and_creates_nothing(db):
    user = _user(db)
    rows = [_quote(db), _quote(db)]
    with pytest.raises(ValidationError, match="Строка 1: вес или габариты изменились"):
        svc.create(db, user_id=user.id, req=_request(rows, weight_override="5"))
    assert db.scalar(select(func.count()).select_from(OrderBatch).where(OrderBatch.user_id == user.id)) == 0
    assert db.scalar(select(func.count()).select_from(OrderDraft).where(OrderDraft.user_id == user.id)) == 0


def test_create_rejects_foreign_token(db):
    user = _user(db)
    qs, rate = _quote(db)
    req = _request([(qs, rate)])
    req.rows[0].public_token = "wrong"
    with pytest.raises(ValidationError, match="Строка 1: расчёт не найден"):
        svc.create(db, user_id=user.id, req=req)


def test_failure_mid_batch_cancels_created_orders(db):
    from app.modules.orders.service import OrdersService

    user = _user(db)
    rows = [_quote(db), _quote(db)]
    real = OrdersService.proceed_to_checkout
    calls = {"n": 0}

    def flaky(self, *a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ValidationError("сбой")
        return real(self, *a, **k)

    with patch.object(OrdersService, "proceed_to_checkout", flaky):
        with pytest.raises(ValidationError, match="Строка 2"):
            svc.create(db, user_id=user.id, req=_request(rows))
    statuses = db.scalars(select(OrderDraft.status).where(OrderDraft.user_id == user.id)).all()
    assert statuses and set(statuses) == {"cancelled"}
    assert db.scalar(select(func.count()).select_from(OrderBatch).where(OrderBatch.user_id == user.id)) == 0


def test_cse_rows_are_recalculated_like_a_single_order(db):
    """CSE: пересчёт при оформлении учитывает платные услуги (объявленная
    ценность / страхование) и тип доставки — у строки CSE он обязан пройти, и
    цена заказа берётся из него. У остальных перевозчиков пересчёта нет."""
    from app.modules.orders.service import OrdersService

    user = _user(db)
    exline = _quote(db, price="4000.00")
    cse = _quote(db, price="5000.00", carrier="cse")
    calls: list[dict] = []

    def fake_cse(self, _db, order_draft, *, delivery_type, insurance, declared_value, overrides=None):
        calls.append({"order": order_draft.id, "delivery_type": delivery_type, "insurance": insurance,
                      "declared_value": declared_value})
        return Decimal("4950.00"), Decimal("5350.00"), "KZT"  # + услуга «объявленная ценность»

    with (
        patch.object(OrdersService, "_persist_recalc", _REAL_PERSIST_RECALC),
        patch.object(OrdersService, "_run_cse_recalc", fake_cse),
        patch.object(OrdersService, "_run_generic_recalc", side_effect=AssertionError("non-CSE recalc")),
    ):
        batch = svc.create(db, user_id=user.id, req=_request([exline, cse], declared_value="100000"))

    orders = {o.carrier_code_snapshot: o for o in svc.orders(db, batch.id)}
    assert len(calls) == 1 and calls[0]["order"] == orders["cse"].id
    assert calls[0] == {"order": orders["cse"].id, "delivery_type": "door_to_door", "insurance": False,
                        "declared_value": 100000.0}
    assert orders["cse"].price_snapshot == Decimal("5350.00")      # цена из пересчёта CSE
    assert orders["exline"].price_snapshot == Decimal("4000.00")   # как в расчёте
    assert batch.total_amount == Decimal("9350.00")


# ── Оплата переводом ─────────────────────────────────────────────────────────


def _order_notifications(db, user_id: int) -> int:
    return db.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == user_id, Notification.type == "order_status"))


def test_bank_transfer_one_reference_one_proof_one_approval(db):
    user, batch = _batch(db, n=2)
    info = svc.initiate_bank_transfer(db, user_id=user.id, batch_id=batch.id)
    assert info.amount_due == Decimal("9000.00") and len(info.payment_ids) == 2
    refs = db.scalars(
        select(PaymentTransaction.payment_reference).where(PaymentTransaction.id.in_(info.payment_ids))
    ).all()
    assert set(refs) == {f"NOVEX-P{batch.id:06d}"}

    before = _order_notifications(db, user.id)
    count = svc.submit_proof(db, user_id=user.id, batch_id=batch.id, file_url="payment_proofs/x.pdf",
                             file_name="x.pdf", file_mime_type="application/pdf", file_size=10, comment=None)
    assert count == 2
    assert svc.state(svc.orders(db, batch.id)) == "payment_under_review"
    # Тихий режим: никаких уведомлений по отдельным заказам пакета.
    assert _order_notifications(db, user.id) == before

    admin = _user(db, RoleCode.ADMIN)
    assert svc.admin_approve(db, batch_id=batch.id, admin_id=admin.id) == 2
    assert [o.status for o in svc.orders(db, batch.id)] == ["dispatch_queued", "dispatch_queued"]
    assert _order_notifications(db, user.id) == before
    batch_notes = db.scalars(select(Notification.title).where(
        Notification.user_id == user.id, Notification.type == "batch_status")).all()
    assert len(batch_notes) == 1 and "оплата подтверждена" in batch_notes[0]


def test_rejected_proof_can_be_reuploaded(db):
    user, batch = _batch(db, n=2)
    first = svc.initiate_bank_transfer(db, user_id=user.id, batch_id=batch.id)
    proof = dict(file_url="p.pdf", file_name="p.pdf", file_mime_type="application/pdf", file_size=1, comment=None)
    svc.submit_proof(db, user_id=user.id, batch_id=batch.id, **proof)
    admin = _user(db, RoleCode.ADMIN)
    assert svc.admin_reject(db, batch_id=batch.id, admin_id=admin.id, reason="не та сумма") == 2
    assert svc.state(svc.orders(db, batch.id)) == "payment_rejected"

    again = svc.initiate_bank_transfer(db, user_id=user.id, batch_id=batch.id)
    assert sorted(again.payment_ids) == sorted(first.payment_ids)  # те же транзакции, новых нет
    assert svc.submit_proof(db, user_id=user.id, batch_id=batch.id, **proof) == 2
    assert svc.state(svc.orders(db, batch.id)) == "payment_under_review"


# ── Оплата по договору ───────────────────────────────────────────────────────


def test_batch_pay_by_contract(db):
    user, batch = _batch(db, n=2)
    db.add(CustomerContract(user_id=user.id, contract_number="Д-1", contract_date=date(2026, 1, 1), status="active"))
    db.flush()
    done = svc.pay_by_contract(db, user_id=user.id, batch_id=batch.id)
    assert len(done) == 2
    assert {o.status for o in svc.orders(db, batch.id)} == {"dispatch_queued"}
    charges = db.scalars(select(ContractCharge).where(ContractCharge.user_id == user.id)).all()
    assert len(charges) == 2 and sum(c.amount for c in charges) == Decimal("9000.00")


def test_batch_pay_by_contract_requires_contract(db):
    user, batch = _batch(db, n=1)
    with pytest.raises(ValidationError, match="нет действующего договора"):
        svc.pay_by_contract(db, user_id=user.id, batch_id=batch.id)


# ── Пакетный расчёт ──────────────────────────────────────────────────────────


def test_quote_dedupes_identical_rows_and_reports_empty_routes():
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    calls: list[str] = []

    async def fake_engine(_db, payload):
        calls.append(payload.to_city)
        if payload.to_city == "Нигдебург":
            return []
        return [QuoteResult(carrier_code="exline", carrier_name="Exline", tariff_code="std",
                            tariff_name="Стандарт", price=Decimal("3000"), currency="KZT",
                            eta_days_min=2, eta_days_max=4, zone=1, chargeable_kg=2.0)]

    req = BatchQuoteRequest.model_validate({
        "from_city": "Алматы", "shipment_type": "parcel",
        "rows": [
            {"to_city": "Астана", "weight_kg": 2, "quantity": 1, "width_cm": 20, "height_cm": 15, "depth_cm": 10},
            {"to_city": " астана ", "weight_kg": 2, "quantity": 1, "width_cm": 20, "height_cm": 15, "depth_cm": 10},
            {"to_city": "Нигдебург", "weight_kg": 1, "quantity": 1, "width_cm": 10, "height_cm": 10, "depth_cm": 10},
        ],
    })

    async def run():
        engine = create_async_engine(TEST_DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1))
        try:
            async with AsyncSession(engine, expire_on_commit=False) as s:
                with patch("app.modules.batches.service.QuotesService.engine_quotes", side_effect=fake_engine):
                    return await svc.quote(s, req)
        finally:
            await engine.dispose()

    res = asyncio.run(run())
    assert len(calls) == 2  # «Астана» и « астана » — один расчёт
    assert [r.error is None for r in res.rows] == [True, True, False]
    assert res.rows[0].quote_session_id != res.rows[1].quote_session_id  # у каждой строки своя сессия
    assert res.rows[0].quotes[0].price >= Decimal("3000")  # цена клиента = перевозчик + наценка


# ── Excel ────────────────────────────────────────────────────────────────────


def test_template_roundtrip_and_cell_errors():
    from io import BytesIO

    from openpyxl import load_workbook

    rows = excel.parse(excel.build_template())
    assert len(rows) == 1 and rows[0]["errors"] == {}
    assert rows[0]["fields"]["recipient_tax_id"] == "900101300123"
    assert rows[0]["fields"]["quantity"] == 1

    wb = load_workbook(BytesIO(excel.build_template()))
    ws = wb.active
    ws.cell(row=3, column=1, value="Без ИИН")
    ws.cell(row=3, column=3, value="123")
    ws.cell(row=3, column=10, value="1.5")
    ws.cell(row=3, column=11, value="abc")
    buf = BytesIO()
    wb.save(buf)
    bad = excel.parse(buf.getvalue())[1]["errors"]
    assert bad["recipient_tax_id"] == "tax_id"
    assert bad["quantity"] == "integer"
    assert bad["weight_kg"] == "number"
    assert bad["recipient_phone"] == "required" and bad["recipient_city"] == "required"


def test_parse_rejects_foreign_file():
    from io import BytesIO

    from openpyxl import Workbook

    wb = Workbook()
    wb.active.cell(row=1, column=1, value="Что-то другое")
    buf = BytesIO()
    wb.save(buf)
    with pytest.raises(excel.ExcelFormatError):
        excel.parse(buf.getvalue())


def test_single_order_flow_still_recalculates_on_both_steps(db):
    """Обычное оформление одного заказа не изменилось: пересчёт (доп. услуги,
    тип доставки) идёт и на шаге данных отправления, и на шаге оплаты."""
    from unittest.mock import MagicMock

    from app.modules.orders.schemas import CreateDraftFromQuoteRequest, UpdateShipmentDetailsRequest
    from app.modules.orders.service import OrdersService
    from app.modules.quotes.schemas import QuoteSelectionRequest
    from app.modules.quotes.service import QuotesService

    user = _user(db)
    qs, rate = _quote(db, carrier="cse")
    QuotesService().select_quote(db, quote_session_id=qs.id, payload=QuoteSelectionRequest(rate_quote_id=rate.id))
    orders = OrdersService()
    draft = orders.create_draft_from_quote(
        db, user_id=user.id, payload=CreateDraftFromQuoteRequest(quote_session_id=qs.id, public_token=qs.public_token)
    )
    req = _request([(qs, rate)])
    persist, cse = MagicMock(), MagicMock(return_value=None)
    with patch.object(OrdersService, "_persist_recalc", persist), patch.object(OrdersService, "_run_cse_recalc", cse):
        orders.update_shipment_details(
            db, user_id=user.id, draft_id=draft.draft_id,
            payload=UpdateShipmentDetailsRequest(
                sender=req.sender, recipient=req.rows[0].recipient, packages=[req.rows[0].package], pd_consent=True,
            ),
        )
        orders.proceed_to_checkout(db, user_id=user.id, draft_id=draft.draft_id)
    persist.assert_called_once()   # шаг «данные отправления»
    cse.assert_called_once()       # финальный пересчёт CSE на шаге оплаты
