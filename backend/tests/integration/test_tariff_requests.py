"""Заявки перевозчика на изменение тарифа: подача, одобрение (в т.ч. с правками и
с будущей даты), конфликт, отклонение, отзыв, Excel. Расчёт видит новую сетку
только с даты начала."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.modules.carriers import tariff_grids
from app.modules.carriers.models import Carrier, CarrierService, CarrierTariffRate, CarrierZoneCity
from app.modules.identity.models import CarrierProfile, Role, RoleCode, User
from app.modules.notifications.models import Notification
from app.modules.tariff_requests import excel
from app.modules.tariff_requests.models import TariffChangeRequest
from app.modules.tariff_requests.service import TariffRequestsService, validate_grid
from tests.integration.conftest import skip_no_db

pytestmark = skip_no_db
svc = TariffRequestsService()


class _FakeRedis:
    def __init__(self):
        self.store = {}

    def get(self, k):
        return self.store.get(k)

    def setex(self, k, _t, v):
        self.store[k] = v

    def delete(self, k):
        self.store.pop(k, None)


@pytest.fixture(autouse=True)
def fake_redis(monkeypatch):
    import app.core.redis as redis_module

    fake = _FakeRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: fake)
    return fake


_seq = iter(range(1, 100_000))


def _role(db, code):
    r = db.scalar(select(Role).where(Role.code == code))
    if r is None:
        r = Role(code=code, name=code.value)
        db.add(r)
        db.flush()
    return r


def _user(db, code):
    u = User(email=f"tr-{next(_seq)}@example.com", password_hash="x", role_id=_role(db, code).id)
    db.add(u)
    db.flush()
    return u


def _carrier(db, code="tablecar"):
    c = Carrier(code=f"{code}{next(_seq)}" if code == "tablecar" else code, name="Табличный", is_active=True)
    db.add(c)
    db.flush()
    s = CarrierService(carrier_id=c.id, code="std", name="Стандарт", is_active=True)
    db.add(s)
    db.flush()
    db.add_all([
        CarrierTariffRate(service_id=s.id, zone=1, weight_from_kg=Decimal("0"), weight_to_kg=Decimal("5"),
                          base_price=Decimal("1500"), currency="KZT", eta_days_min=2, eta_days_max=4),
        CarrierTariffRate(service_id=s.id, zone=1, weight_from_kg=Decimal("5"), weight_to_kg=None,
                          base_price=Decimal("2500"), per_unit_price=Decimal("300"),
                          per_unit_weight_kg=Decimal("1"), currency="KZT", eta_days_min=2, eta_days_max=4),
        CarrierZoneCity(carrier_id=c.id, city_name="Алматы", city_name_normalized="алматы", zone=1),
        CarrierZoneCity(carrier_id=c.id, city_name="Астана", city_name_normalized="астана", zone=1),
    ])
    carrier_user = _user(db, RoleCode.CARRIER)
    db.add(CarrierProfile(user_id=carrier_user.id, carrier_id=c.id))
    db.flush()
    return c, s, carrier_user


def _rows(small="1700", big="2800"):
    return [
        {"zone": 1, "weight_from_kg": 0, "weight_to_kg": 5, "base_price": small, "eta_days_min": 2, "eta_days_max": 4},
        {"zone": 1, "weight_from_kg": 5, "weight_to_kg": None, "base_price": big, "per_unit_price": 300,
         "per_unit_weight_kg": 1, "eta_days_min": 2, "eta_days_max": 4},
    ]


def _price(db, carrier_code, kg=2.0):
    from app.modules.carriers.tariff_engine import _calculate_from_db

    db.expire_all()
    tariff_grids.invalidate_tariff_grids()
    return [q.price for q in _calculate_from_db(db, "Алматы", "Астана", 1, kg) if q.carrier_code == carrier_code]


# ── Проверка сетки ───────────────────────────────────────────────────────────


def test_validate_grid_rules():
    assert validate_grid(_rows("1700.00")) == validate_grid(_rows("1700"))  # канонический вид
    with pytest.raises(ValidationError, match="пересекаются"):
        validate_grid([{"zone": 1, "weight_from_kg": 0, "weight_to_kg": 5, "base_price": 1},
                       {"zone": 1, "weight_from_kg": 3, "weight_to_kg": 9, "base_price": 1}])
    with pytest.raises(ValidationError, match="Строка 1"):
        validate_grid([{"zone": 1, "weight_from_kg": 5, "weight_to_kg": 2, "base_price": 1}])
    with pytest.raises(ValidationError, match="пуста"):
        validate_grid([])


# ── Подача ───────────────────────────────────────────────────────────────────


def test_create_request_notifies_staff_and_blocks_second_pending(db):
    c, s, cu = _carrier(db)
    admin = _user(db, RoleCode.ADMIN)
    today = tariff_grids.kz_today()
    req = svc.create(db, carrier_id=c.id, user_id=cu.id, service_id=s.id, rows=_rows(),
                     effective_from=today, comment="рост цен")
    assert req.status == "pending" and len(req.base_rows) == 2
    assert db.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == admin.id, Notification.type == "tariff_request")) == 1
    with pytest.raises(ConflictError):
        svc.create(db, carrier_id=c.id, user_id=cu.id, service_id=s.id, rows=_rows("1800"),
                   effective_from=today, comment=None)


def test_create_rejections(db):
    c, s, cu = _carrier(db)
    today = tariff_grids.kz_today()
    with pytest.raises(ValidationError, match="в прошлом"):
        svc.create(db, carrier_id=c.id, user_id=cu.id, service_id=s.id, rows=_rows(),
                   effective_from=today - timedelta(days=1), comment=None)
    with pytest.raises(ValidationError, match="не изменилась"):
        svc.create(db, carrier_id=c.id, user_id=cu.id, service_id=s.id, rows=_rows("1500.00", "2500"),
                   effective_from=today, comment=None)
    other, _, _ = _carrier(db)
    with pytest.raises(NotFoundError):
        svc.create(db, carrier_id=other.id, user_id=cu.id, service_id=s.id, rows=_rows(),
                   effective_from=today, comment=None)


def test_live_priced_carriers_cannot_request(db):
    c, s, cu = _carrier(db, code="exline")
    with pytest.raises(ValidationError, match="из его API"):
        svc.create(db, carrier_id=c.id, user_id=cu.id, service_id=s.id, rows=_rows(),
                   effective_from=tariff_grids.kz_today(), comment=None)


# ── Одобрение ────────────────────────────────────────────────────────────────


def test_approve_today_switches_pricing_and_notifies_carrier(db):
    c, s, cu = _carrier(db)
    admin = _user(db, RoleCode.ADMIN)
    assert _price(db, c.code) == [Decimal("1500")]
    req = svc.create(db, carrier_id=c.id, user_id=cu.id, service_id=s.id, rows=_rows("1700"),
                     effective_from=tariff_grids.kz_today(), comment=None)
    svc.approve(db, request_id=req.id, admin_id=admin.id)

    assert req.status == "approved"
    assert _price(db, c.code) == [Decimal("1700")]
    versions = db.scalars(select(CarrierTariffRate.version).where(
        CarrierTariffRate.service_id == s.id, CarrierTariffRate.is_active.is_(True))).all()
    assert set(versions) == {2}
    note = db.scalar(
        select(Notification.title).where(Notification.user_id == cu.id, Notification.type == "tariff_request")
    )
    assert "одобрена" in note


def test_approve_future_date_keeps_old_price_until_then(db):
    c, s, cu = _carrier(db)
    admin = _user(db, RoleCode.ADMIN)
    today = tariff_grids.kz_today()
    start = today + timedelta(days=5)
    req = svc.create(db, carrier_id=c.id, user_id=cu.id, service_id=s.id, rows=_rows("1900"),
                     effective_from=start, comment=None)
    svc.approve(db, request_id=req.id, admin_id=admin.id)

    assert _price(db, c.code) == [Decimal("1500")]  # сегодня — старая сетка
    with patch.object(tariff_grids, "kz_today", return_value=start - timedelta(days=1)):
        assert _price(db, c.code) == [Decimal("1500")]
    with patch.object(tariff_grids, "kz_today", return_value=start):
        assert _price(db, c.code) == [Decimal("1900")]  # с даты начала — новая


def test_approve_with_changes(db):
    c, s, cu = _carrier(db)
    admin = _user(db, RoleCode.ADMIN)
    req = svc.create(db, carrier_id=c.id, user_id=cu.id, service_id=s.id, rows=_rows("2000"),
                     effective_from=tariff_grids.kz_today(), comment=None)
    svc.approve(db, request_id=req.id, admin_id=admin.id, rows=_rows("1800"), comment="1800, не 2000")
    assert req.status == "approved_with_changes"
    assert _price(db, c.code) == [Decimal("1800")]


def test_conflict_when_grid_changed_after_submission(db):
    c, s, cu = _carrier(db)
    admin = _user(db, RoleCode.ADMIN)
    req = svc.create(db, carrier_id=c.id, user_id=cu.id, service_id=s.id, rows=_rows("1700"),
                     effective_from=tariff_grids.kz_today(), comment=None)
    rate = db.scalar(select(CarrierTariffRate).where(CarrierTariffRate.service_id == s.id,
                                                      CarrierTariffRate.weight_from_kg == 0))
    rate.base_price = Decimal("1600")  # админ поправил вручную после подачи
    db.flush()
    assert svc.has_conflict(db, req)
    with pytest.raises(ConflictError):
        svc.approve(db, request_id=req.id, admin_id=admin.id)
    svc.approve(db, request_id=req.id, admin_id=admin.id, force=True)
    assert _price(db, c.code) == [Decimal("1700")]


# ── Отклонение и отзыв ───────────────────────────────────────────────────────


def test_reject_requires_reason_and_keeps_grid(db):
    c, s, cu = _carrier(db)
    admin = _user(db, RoleCode.ADMIN)
    req = svc.create(db, carrier_id=c.id, user_id=cu.id, service_id=s.id, rows=_rows("9000"),
                     effective_from=tariff_grids.kz_today(), comment=None)
    with pytest.raises(ValidationError):
        svc.reject(db, request_id=req.id, admin_id=admin.id, comment="")
    svc.reject(db, request_id=req.id, admin_id=admin.id, comment="слишком дорого")
    assert req.status == "rejected" and _price(db, c.code) == [Decimal("1500")]
    with pytest.raises(ValidationError, match="уже рассмотрена"):
        svc.approve(db, request_id=req.id, admin_id=admin.id)


def test_withdraw_only_own_pending(db):
    c, s, cu = _carrier(db)
    other, _, _ = _carrier(db)
    req = svc.create(db, carrier_id=c.id, user_id=cu.id, service_id=s.id, rows=_rows(),
                     effective_from=tariff_grids.kz_today(), comment=None)
    with pytest.raises(NotFoundError):
        svc.withdraw(db, carrier_id=other.id, request_id=req.id)
    svc.withdraw(db, carrier_id=c.id, request_id=req.id)
    assert db.get(TariffChangeRequest, req.id).status == "withdrawn"
    # после отзыва можно подать новую
    svc.create(db, carrier_id=c.id, user_id=cu.id, service_id=s.id, rows=_rows("1650"),
               effective_from=tariff_grids.kz_today(), comment=None)


# ── Excel ────────────────────────────────────────────────────────────────────


def test_excel_roundtrip(db):
    c, s, _ = _carrier(db)
    current = svc.current_grid(db, s.id)
    parsed = excel.parse(excel.build(current))
    assert validate_grid(parsed) == current
