"""Расчёт по табличным тарифам: только активные строки, тот же результат, кэш."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.modules.carriers import tariff_engine, tariff_grids
from app.modules.carriers.models import (
    Carrier,
    CarrierService,
    CarrierTariffRate,
    CarrierZoneCity,
)
from tests.integration.conftest import skip_no_db

pytestmark = skip_no_db


class _FakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}

    def get(self, key):
        return self.store.get(key)

    def setex(self, key, _ttl, value):
        self.store[key] = value

    def delete(self, key):
        self.store.pop(key, None)


@pytest.fixture
def fake_redis(monkeypatch):
    import app.core.redis as redis_module

    fake = _FakeRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: fake)
    return fake


def _rate(service_id, zone, wf, wt, base, *, per=None, per_w=None, active=True):
    return CarrierTariffRate(
        service_id=service_id, zone=zone,
        weight_from_kg=Decimal(wf), weight_to_kg=Decimal(wt) if wt is not None else None,
        base_price=Decimal(base),
        per_unit_price=Decimal(per) if per is not None else None,
        per_unit_weight_kg=Decimal(per_w) if per_w is not None else None,
        currency="KZT", eta_days_min=2, eta_days_max=4, is_active=active,
    )


@pytest.fixture
def grid(db):
    carrier = Carrier(code="testcar", name="Test Carrier", is_active=True)
    db.add(carrier)
    db.flush()
    svc = CarrierService(carrier_id=carrier.id, code="std", name="Стандарт", is_active=True)
    db.add(svc)
    db.flush()
    db.add_all([
        _rate(svc.id, 1, "0", "5", "1500.00"),
        _rate(svc.id, 1, "5", None, "2500.00", per="300.00", per_w="1.0"),
        # Выключенная старая сетка с той же зоной и весом — не должна участвовать.
        _rate(svc.id, 1, "0", "5", "999.00", active=False),
        _rate(svc.id, 2, "0", None, "4000.00"),
    ])
    db.add_all([
        CarrierZoneCity(carrier_id=carrier.id, city_name="Алматы", city_name_normalized="алматы", zone=1),
        CarrierZoneCity(carrier_id=carrier.id, city_name="Астана", city_name_normalized="астана", zone=1),
    ])
    db.flush()
    db.expire_all()
    return carrier


def _old_way(db, kg):
    """Как считалось до изменения: все строки из ORM, фильтр в Python."""
    carriers = db.scalars(
        select(Carrier).where(Carrier.is_active.is_(True)).options(
            selectinload(Carrier.services).selectinload(CarrierService.tariff_rates),
            selectinload(Carrier.zone_cities),
        )
    ).all()
    return tariff_engine._quotes_from_carriers(list(carriers), "Алматы", "Астана", 1, kg)


def _key(q):
    return (q.carrier_code, q.tariff_code, q.price, q.currency, q.eta_days_min, q.eta_days_max, q.zone)


@pytest.mark.parametrize("kg", [1.0, 5.0, 7.5, 20.0])
def test_same_quotes_as_before_and_inactive_rows_ignored(db, grid, fake_redis, kg):
    old = sorted(_key(q) for q in _old_way(db, kg) if q.carrier_code == "testcar")
    db.expire_all()
    new = sorted(
        _key(q)
        for q in tariff_engine._calculate_from_db(db, "Алматы", "Астана", 1, kg)
        if q.carrier_code == "testcar"
    )
    assert new == old
    assert all(q[2] != Decimal("999") for q in new)


def test_cache_roundtrip_and_invalidation(db, grid, fake_redis):
    first = tariff_grids.load_active_grids(db)
    assert tariff_grids._cache_key() in fake_redis.store
    # Из кэша приходит то же самое (включая Decimal-поля).
    assert tariff_grids.load_active_grids(db) == first

    # Новая строка не видна до сброса кэша и видна после.
    svc = db.scalar(select(CarrierService).where(CarrierService.carrier_id == grid.id))
    db.add(_rate(svc.id, 3, "0", None, "7000.00"))
    db.flush()
    assert not any(r.zone == 3 for c in tariff_grids.load_active_grids(db) for s in c.services for r in s.tariff_rates)
    tariff_grids.invalidate_tariff_grids()
    db.expire_all()
    assert any(r.zone == 3 for c in tariff_grids.load_active_grids(db) for s in c.services for r in s.tariff_rates)


def test_effective_dates_are_respected(db, grid, fake_redis):
    """Строка с будущей датой начала ещё не действует, с прошедшей датой окончания —
    уже не действует; строка без дат (как раньше) действует."""
    from datetime import timedelta

    today = tariff_grids.kz_today()
    svc = db.scalar(select(CarrierService).where(CarrierService.carrier_id == grid.id))
    future = _rate(svc.id, 5, "0", None, "8000.00")
    future.effective_from = today + timedelta(days=3)
    expired = _rate(svc.id, 6, "0", None, "9000.00")
    expired.effective_from = today - timedelta(days=30)
    expired.effective_to = today - timedelta(days=1)
    starts_today = _rate(svc.id, 7, "0", None, "7000.00")
    starts_today.effective_from = today
    db.add_all([future, expired, starts_today])
    db.flush()
    db.expire_all()

    zones = {
        r.zone
        for c in tariff_grids.load_active_grids(db) if c.code == "testcar"
        for s in c.services for r in s.tariff_rates
    }
    assert 7 in zones and 1 in zones
    assert 5 not in zones and 6 not in zones
