"""Активные тарифные сетки перевозчиков для расчёта — с коротким кэшем в Redis.

Раньше каждый расчёт загружал всех перевозчиков со всеми строками тарифов,
включая выключенные (их становится больше с каждой загрузкой сетки), и
фильтровал уже в Python. Теперь:
  * из БД берутся только активные строки (фильтр в SQL);
  * результат — неизменяемый снимок простых объектов — кэшируется в Redis
    на минуту и общий для всех процессов;
  * любое изменение перевозчиков / услуг / тарифов / зон в админке вызывает
    ``invalidate_tariff_grids()`` — следующий расчёт видит новые цены сразу.

Снимок повторяет атрибуты ORM-моделей, которые читает tariff_engine
(``_quotes_from_carriers`` / ``_db_rate_price``), поэтому расчёт не меняется.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from app.modules.carriers.models import Carrier, CarrierService, CarrierTariffRate

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_CACHE_KEY_PREFIX = "tariff_grids:v2:"


def _cache_key() -> str:
    # Ключ на день: в полночь новая дата — новый снимок (сетка «с 1-го числа»).
    return _CACHE_KEY_PREFIX + kz_today().isoformat()
_CACHE_TTL_SECONDS = 60


@dataclass(frozen=True)
class RateRow:
    zone: int
    weight_from_kg: Decimal
    weight_to_kg: Decimal | None
    base_price: Decimal
    per_unit_price: Decimal | None
    per_unit_weight_kg: Decimal | None
    currency: str
    eta_days_min: int | None
    eta_days_max: int | None
    # В снимок попадают только активные строки; поле оставлено, потому что
    # tariff_engine фильтрует по нему.
    is_active: bool = True


@dataclass(frozen=True)
class ServiceGrid:
    code: str
    name: str
    is_active: bool
    tariff_rates: tuple[RateRow, ...]


@dataclass(frozen=True)
class ZoneCity:
    city_name_normalized: str
    zone: int


@dataclass(frozen=True)
class CarrierGrid:
    code: str
    name: str
    zone_cities: tuple[ZoneCity, ...]
    services: tuple[ServiceGrid, ...]


_DECIMAL_FIELDS = ("weight_from_kg", "weight_to_kg", "base_price", "per_unit_price", "per_unit_weight_kg")

# Казахстан с 2024 года в одном поясе UTC+5. «Тариф с 1-го числа» — по местной дате.
_KZ_TZ = timezone(timedelta(hours=5))


def kz_today() -> date:
    return datetime.now(_KZ_TZ).date()


def rate_in_force(day: date):
    """SQL-условие «строка тарифа действует в этот день»: активна, уже началась
    (effective_from) и ещё не закончилась (effective_to пусто или не раньше дня).
    Так одобренная заранее сетка включается сама в свою дату."""
    return (
        CarrierTariffRate.is_active.is_(True)
        & (CarrierTariffRate.effective_from <= day)
        & or_(CarrierTariffRate.effective_to.is_(None), CarrierTariffRate.effective_to >= day)
    )


def _query():
    return (
        select(Carrier)
        .where(Carrier.is_active.is_(True))
        .order_by(Carrier.id)
        .options(
            selectinload(Carrier.services).selectinload(
                CarrierService.tariff_rates.and_(rate_in_force(kz_today()))
            ),
            selectinload(Carrier.zone_cities),
        )
    )


def _in_force(r: CarrierTariffRate, day: date) -> bool:
    return bool(r.is_active) and r.effective_from <= day and (r.effective_to is None or r.effective_to >= day)


def _snapshot(carriers: list[Carrier]) -> list[CarrierGrid]:
    today = kz_today()
    return [
        CarrierGrid(
            code=c.code,
            name=c.name,
            zone_cities=tuple(ZoneCity(z.city_name_normalized, z.zone) for z in c.zone_cities),
            services=tuple(
                ServiceGrid(
                    code=s.code,
                    name=s.name,
                    is_active=s.is_active,
                    tariff_rates=tuple(
                        RateRow(
                            zone=r.zone,
                            weight_from_kg=r.weight_from_kg,
                            weight_to_kg=r.weight_to_kg,
                            base_price=r.base_price,
                            per_unit_price=r.per_unit_price,
                            per_unit_weight_kg=r.per_unit_weight_kg,
                            currency=r.currency,
                            eta_days_min=r.eta_days_min,
                            eta_days_max=r.eta_days_max,
                        )
                        # Подстраховка: если коллекция уже была загружена в сессии
                        # целиком, недействующие строки всё равно не попадут в снимок.
                        for r in s.tariff_rates
                        if _in_force(r, today)
                    ),
                )
                for s in c.services
            ),
        )
        for c in carriers
    ]


# ── Кэш ───────────────────────────────────────────────────────────────────────


def _encode(grids: list[CarrierGrid]) -> str:
    return json.dumps([asdict(g) for g in grids], default=str)


def _decode(raw: str | bytes) -> list[CarrierGrid]:
    def rate(d: dict) -> RateRow:
        for f in _DECIMAL_FIELDS:
            if d[f] is not None:
                d[f] = Decimal(d[f])
        return RateRow(**d)

    return [
        CarrierGrid(
            code=c["code"],
            name=c["name"],
            zone_cities=tuple(ZoneCity(**z) for z in c["zone_cities"]),
            services=tuple(
                ServiceGrid(
                    code=s["code"],
                    name=s["name"],
                    is_active=s["is_active"],
                    tariff_rates=tuple(rate(r) for r in s["tariff_rates"]),
                )
                for s in c["services"]
            ),
        )
        for c in json.loads(raw)
    ]


def _read_cache() -> list[CarrierGrid] | None:
    try:
        from app.core.redis import get_redis

        raw = get_redis().get(_cache_key())
        if raw:
            return _decode(raw)  # type: ignore[arg-type]
    except Exception as exc:
        logger.debug("tariff grids cache read failed: %s", exc)
    return None


def _write_cache(grids: list[CarrierGrid]) -> None:
    try:
        from app.core.redis import get_redis

        get_redis().setex(_cache_key(), _CACHE_TTL_SECONDS, _encode(grids))
    except Exception as exc:
        logger.debug("tariff grids cache write failed: %s", exc)


def invalidate_tariff_grids() -> None:
    """Сбросить кэш после любого изменения перевозчиков, услуг, тарифов или зон."""
    try:
        from app.core.redis import get_redis

        get_redis().delete(_cache_key())
    except Exception as exc:
        # Без Redis кэша тоже нет — устаревших данных не останется.
        logger.warning("tariff grids cache invalidation failed: %s", exc)


# ── Загрузка ──────────────────────────────────────────────────────────────────


def load_active_grids(db: Session) -> list[CarrierGrid]:
    cached = _read_cache()
    if cached is not None:
        return cached
    grids = _snapshot(list(db.scalars(_query()).all()))
    _write_cache(grids)
    return grids


async def load_active_grids_async(db: AsyncSession) -> list[CarrierGrid]:
    cached = _read_cache()
    if cached is not None:
        return cached
    result = await db.execute(_query())
    grids = _snapshot(list(result.scalars().all()))
    _write_cache(grids)
    return grids
