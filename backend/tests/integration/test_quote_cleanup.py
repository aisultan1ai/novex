"""Очистка истёкших расчётов: удаляются только сессии без заказов, вместе с тарифами.

Раньше очистка делала один SQL DELETE по quote_sessions и падала на внешнем
ключе rate_quotes → quote_sessions (ORM-каскад при таком запросе не работает).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from app.modules.identity.models import Role, RoleCode, User
from app.modules.orders.models import OrderDraft
from app.modules.quotes.models import QuoteSession, RateQuote
from tests.integration.conftest import skip_no_db
from workers.jobs import cleanup_expired_files, refresh_quote_cache

pytestmark = skip_no_db


def _session(db, *, expires_at: datetime | None, created_at: datetime | None = None) -> QuoteSession:
    qs = QuoteSession(
        from_country="KZ", from_city="Алматы", to_country="KZ", to_city="Астана",
        shipment_type="parcel", weight_kg=Decimal("1"), quantity=1,
        width_cm=Decimal("10"), height_cm=Decimal("10"), depth_cm=Decimal("10"),
        expires_at=expires_at,
    )
    if created_at is not None:
        qs.created_at = created_at
    db.add(qs)
    db.flush()
    for code in ("exline", "cse"):
        db.add(RateQuote(
            quote_session_id=qs.id, carrier_code=code, carrier_name=code, tariff_name="Стандарт",
            price=Decimal("1000"), currency="KZT", eta_days_min=1, eta_days_max=2,
        ))
    db.flush()
    return qs


def _order_for(db, qs: QuoteSession) -> OrderDraft:
    role = db.scalar(select(Role).where(Role.code == RoleCode.CUSTOMER))
    if role is None:
        role = Role(code=RoleCode.CUSTOMER, name="Customer")
        db.add(role)
        db.flush()
    user = User(email=f"cleanup-{qs.id}@example.com", password_hash="x", role_id=role.id)
    db.add(user)
    db.flush()
    rate = db.scalars(select(RateQuote).where(RateQuote.quote_session_id == qs.id)).first()
    order = OrderDraft(
        user_id=user.id, quote_session_id=qs.id, selected_rate_quote_id=rate.id,
        carrier_code_snapshot="exline", carrier_name_snapshot="Exline",
        tariff_name_snapshot="Стандарт", price_snapshot=Decimal("1000"), currency_snapshot="KZT",
        eta_days_min_snapshot=1, eta_days_max_snapshot=2,
        from_country_snapshot="KZ", from_city_snapshot="Алматы",
        to_country_snapshot="KZ", to_city_snapshot="Астана", shipment_type_snapshot="parcel",
    )
    db.add(order)
    db.flush()
    return order


def _exists(db, qs_id: int) -> bool:
    return db.get(QuoteSession, qs_id) is not None


def _rates(db, qs_id: int) -> int:
    return db.scalar(select(func.count()).select_from(RateQuote).where(RateQuote.quote_session_id == qs_id))


def test_expired_sessions_without_orders_are_removed_with_their_rates(db):
    now = datetime.utcnow()
    expired = _session(db, expires_at=now - timedelta(hours=1))
    expired_with_order = _session(db, expires_at=now - timedelta(hours=1))
    _order_for(db, expired_with_order)
    fresh = _session(db, expires_at=now + timedelta(hours=1))
    ids = (expired.id, expired_with_order.id, fresh.id)
    db.expunge_all()

    cleanup_expired_files._delete_expired_quote_sessions(db, now)
    db.commit()

    assert not _exists(db, ids[0]) and _rates(db, ids[0]) == 0
    # Заказ должен открываться и после истечения расчёта.
    assert _exists(db, ids[1]) and _rates(db, ids[1]) == 2
    assert _exists(db, ids[2]) and _rates(db, ids[2]) == 2


def test_legacy_sessions_without_expiry_are_removed_except_ordered(db):
    old = datetime.utcnow() - timedelta(days=3)
    legacy = _session(db, expires_at=None, created_at=old)
    legacy_with_order = _session(db, expires_at=None, created_at=old)
    _order_for(db, legacy_with_order)
    ids = (legacy.id, legacy_with_order.id)
    db.expunge_all()

    refresh_quote_cache._delete_stale_sessions(db)
    db.commit()

    assert not _exists(db, ids[0]) and _rates(db, ids[0]) == 0
    assert _exists(db, ids[1]) and _rates(db, ids[1]) == 2
