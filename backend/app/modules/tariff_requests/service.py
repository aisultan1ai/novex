"""Заявки перевозчика на изменение тарифа: подача, отзыв, одобрение / отклонение.

Только для перевозчиков с табличными тарифами. Цены CSE и Exline приходят из
их API в момент расчёта; табличная сетка для них молча заменила бы живой
расчёт (tariff_engine берёт таблицу, если в ней есть ставки перевозчика).

Одобрение применяет сетку одной транзакцией новой версией с даты начала:
старые строки получают effective_to = дата − 1 день, новые — version + 1 и
effective_from = дата. Расчёт (tariff_grids.rate_in_force) сам переключится
на новую сетку в эту дату. Уже оформленные заказы не затрагиваются — цены в
них зафиксированы в снимках.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import date, timedelta
from decimal import Decimal

from pydantic import BaseModel, Field, model_validator
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.common.time_utils import utcnow
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.i18n import Bi
from app.modules.carriers.models import Carrier, CarrierService, CarrierTariffRate
from app.modules.carriers.tariff_grids import kz_today, rate_in_force
from app.modules.tariff_requests.models import (
    APPROVED,
    APPROVED_WITH_CHANGES,
    PENDING,
    REJECTED,
    WITHDRAWN,
    TariffChangeRequest,
)

logger = logging.getLogger(__name__)

# Цены считаются живым API перевозчика — табличные заявки для них запрещены.
LIVE_PRICED_CARRIERS = frozenset({"cse", "exline"})
MAX_GRID_ROWS = 500

_FIELDS = (
    "zone", "weight_from_kg", "weight_to_kg", "base_price", "per_unit_price",
    "per_unit_weight_kg", "eta_days_min", "eta_days_max",
)


class TariffRow(BaseModel):
    zone: int = Field(ge=0, le=20)
    weight_from_kg: Decimal = Field(ge=0, le=100000)
    weight_to_kg: Decimal | None = Field(default=None, gt=0, le=100000)
    base_price: Decimal = Field(gt=0, le=100_000_000)
    per_unit_price: Decimal | None = Field(default=None, ge=0, le=100_000_000)
    per_unit_weight_kg: Decimal | None = Field(default=None, gt=0, le=10000)
    eta_days_min: int | None = Field(default=None, ge=0, le=365)
    eta_days_max: int | None = Field(default=None, ge=0, le=365)

    @model_validator(mode="after")
    def _ranges(self) -> TariffRow:
        if self.weight_to_kg is not None and self.weight_to_kg <= self.weight_from_kg:
            raise ValueError("«Вес до» должен быть больше «веса от»")
        if self.eta_days_min is not None and self.eta_days_max is not None and self.eta_days_max < self.eta_days_min:
            raise ValueError("Максимальный срок меньше минимального")
        return self


def _num(v: Decimal | None) -> str | None:
    """Каноническая запись числа: «1500.00» и «1500» — одно и то же."""
    if v is None:
        return None
    return format(Decimal(v).normalize(), "f")


def canonical(row: TariffRow) -> dict:
    return {
        "zone": row.zone,
        "weight_from_kg": _num(row.weight_from_kg),
        "weight_to_kg": _num(row.weight_to_kg),
        "base_price": _num(row.base_price),
        "per_unit_price": _num(row.per_unit_price),
        "per_unit_weight_kg": _num(row.per_unit_weight_kg),
        "eta_days_min": row.eta_days_min,
        "eta_days_max": row.eta_days_max,
    }


def _sort_key(r: dict) -> tuple:
    return (r["zone"], Decimal(r["weight_from_kg"]))


def validate_grid(rows: list[dict]) -> list[dict]:
    """Проверить сетку и привести к каноническому виду (отсортирована по зоне и весу)."""
    if not rows:
        raise ValidationError("Сетка пуста — добавьте хотя бы одну строку.")
    if len(rows) > MAX_GRID_ROWS:
        raise ValidationError(f"Слишком много строк в сетке (максимум {MAX_GRID_ROWS}).")
    out: list[dict] = []
    for i, raw in enumerate(rows, start=1):
        try:
            out.append(canonical(TariffRow.model_validate(raw)))
        except PydanticValidationError as exc:
            msg = exc.errors()[0].get("msg", "ошибка").removeprefix("Value error, ")
            raise ValidationError(f"Строка {i}: {msg}") from exc
    out.sort(key=_sort_key)
    # Диапазоны веса в одной зоне не должны пересекаться — иначе расчёт возьмёт
    # первую подходящую строку и вторая молча не будет работать.
    for prev, cur in zip(out, out[1:], strict=False):
        if prev["zone"] != cur["zone"]:
            continue
        if prev["weight_to_kg"] is None or Decimal(cur["weight_from_kg"]) < Decimal(prev["weight_to_kg"]):
            raise ValidationError(
                f"Зона {cur['zone']}: диапазоны веса пересекаются (от {cur['weight_from_kg']} кг)."
            )
    return out


def rate_to_canonical(r: CarrierTariffRate) -> dict:
    return canonical(TariffRow(
        zone=r.zone, weight_from_kg=r.weight_from_kg, weight_to_kg=r.weight_to_kg, base_price=r.base_price,
        per_unit_price=r.per_unit_price, per_unit_weight_kg=r.per_unit_weight_kg,
        eta_days_min=r.eta_days_min, eta_days_max=r.eta_days_max,
    ))


def grid_hash(rows: list[dict]) -> str:
    return hashlib.sha256(json.dumps(sorted(rows, key=_sort_key), sort_keys=True).encode()).hexdigest()


class TariffRequestsService:
    # ── Общее ─────────────────────────────────────────────────────────────────

    def current_grid(self, db: Session, service_id: int) -> list[dict]:
        """Сетка, действующая сегодня (то, что сейчас видит расчёт)."""
        rates = db.scalars(
            select(CarrierTariffRate)
            .where(CarrierTariffRate.service_id == service_id, rate_in_force(kz_today()))
            .order_by(CarrierTariffRate.zone, CarrierTariffRate.weight_from_kg)
        ).all()
        return sorted((rate_to_canonical(r) for r in rates), key=_sort_key)

    def _service_of_carrier(self, db: Session, carrier_id: int, service_id: int) -> tuple[Carrier, CarrierService]:
        service = db.get(CarrierService, service_id)
        if service is None or service.carrier_id != carrier_id:
            raise NotFoundError("Услуга не найдена")
        carrier = db.get(Carrier, carrier_id)
        if carrier is None:
            raise NotFoundError("Перевозчик не найден")
        return carrier, service

    def get(self, db: Session, request_id: int) -> TariffChangeRequest:
        req = db.get(TariffChangeRequest, request_id)
        if req is None:
            raise NotFoundError("Заявка не найдена.")
        return req

    def pending_count(self, db: Session) -> int:
        return db.scalar(
            select(func.count()).select_from(TariffChangeRequest).where(TariffChangeRequest.status == PENDING)
        ) or 0

    # ── Перевозчик ────────────────────────────────────────────────────────────

    def create(
        self, db: Session, *, carrier_id: int, user_id: int, service_id: int, rows: list[dict],
        effective_from: date, comment: str | None,
    ) -> TariffChangeRequest:
        carrier, service = self._service_of_carrier(db, carrier_id, service_id)
        if carrier.code.lower() in LIVE_PRICED_CARRIERS:
            raise ValidationError("Цены этого перевозчика приходят из его API — заявка на тариф не нужна.")
        if effective_from < kz_today():
            raise ValidationError("Дата начала действия не может быть в прошлом.")
        proposed = validate_grid(rows)
        base = self.current_grid(db, service_id)
        if grid_hash(proposed) == grid_hash(base):
            raise ValidationError("Сетка не изменилась — менять нечего.")
        open_req = db.scalar(select(TariffChangeRequest.id).where(
            TariffChangeRequest.service_id == service_id, TariffChangeRequest.status == PENDING))
        if open_req:
            raise ConflictError("По этой услуге уже есть заявка на рассмотрении — дождитесь решения или отзовите её.")

        req = TariffChangeRequest(
            carrier_id=carrier_id, service_id=service_id, status=PENDING, base_rows=base, proposed_rows=proposed,
            effective_from=effective_from, carrier_comment=(comment or "").strip() or None,
            created_by_user_id=user_id,
        )
        db.add(req)
        db.flush()
        self._notify_staff(db, req, carrier, service)
        db.commit()
        db.refresh(req)
        logger.info("Tariff request %s created: carrier=%s service=%s", req.id, carrier.code, service_id)
        return req

    def withdraw(self, db: Session, *, carrier_id: int, request_id: int) -> TariffChangeRequest:
        req = self.get(db, request_id)
        if req.carrier_id != carrier_id:
            raise NotFoundError("Заявка не найдена.")
        if req.status != PENDING:
            raise ValidationError("Отозвать можно только заявку на рассмотрении.")
        req.status = WITHDRAWN
        db.commit()
        return req

    def list_requests(
        self, db: Session, *, carrier_id: int | None = None, status: str | None = None
    ) -> list[TariffChangeRequest]:
        q = select(TariffChangeRequest)
        if carrier_id is not None:
            q = q.where(TariffChangeRequest.carrier_id == carrier_id)
        if status:
            q = q.where(TariffChangeRequest.status == status)
        return list(db.scalars(q.order_by(TariffChangeRequest.id.desc()).limit(200)).all())

    # ── Админ ─────────────────────────────────────────────────────────────────

    def has_conflict(self, db: Session, req: TariffChangeRequest) -> bool:
        """Сетку меняли после подачи заявки (вручную или другой заявкой)?"""
        return grid_hash(self.current_grid(db, req.service_id)) != grid_hash(req.base_rows)

    def approve(
        self, db: Session, *, request_id: int, admin_id: int, rows: list[dict] | None = None,
        effective_from: date | None = None, comment: str | None = None, force: bool = False,
    ) -> TariffChangeRequest:
        req = self.get(db, request_id)
        if req.status != PENDING:
            raise ValidationError("Заявка уже рассмотрена.")
        final = validate_grid(rows) if rows is not None else list(req.proposed_rows)
        with_changes = grid_hash(final) != grid_hash(req.proposed_rows)
        if self.has_conflict(db, req) and not force:
            raise ConflictError(
                "Сетку изменили после подачи заявки — сравните с текущей и подтвердите применение."
            )
        # Задним числом не применяем: если дата уже прошла — с сегодняшнего дня.
        start = max(effective_from or req.effective_from, kz_today())
        self._apply(db, req.service_id, final, start)

        req.status = APPROVED_WITH_CHANGES if with_changes else APPROVED
        req.applied_rows = final
        req.applied_from = start
        req.admin_comment = (comment or "").strip() or None
        req.reviewed_by_user_id = admin_id
        req.reviewed_at = utcnow()
        self._notify_carrier(db, req)
        db.commit()
        db.refresh(req)
        self._invalidate()
        logger.info("Tariff request %s %s from %s", req.id, req.status, start)
        return req

    def reject(self, db: Session, *, request_id: int, admin_id: int, comment: str) -> TariffChangeRequest:
        req = self.get(db, request_id)
        if req.status != PENDING:
            raise ValidationError("Заявка уже рассмотрена.")
        if not comment or len(comment.strip()) < 3:
            raise ValidationError("Укажите причину отклонения.")
        req.status = REJECTED
        req.admin_comment = comment.strip()
        req.reviewed_by_user_id = admin_id
        req.reviewed_at = utcnow()
        self._notify_carrier(db, req)
        db.commit()
        db.refresh(req)
        return req

    def _apply(self, db: Session, service_id: int, rows: list[dict], start: date) -> None:
        """Новая версия сетки с даты start; прежние строки заканчиваются накануне."""
        today = kz_today()
        all_rates = db.scalars(
            select(CarrierTariffRate).where(CarrierTariffRate.service_id == service_id).with_for_update()
        ).all()
        next_version = max((r.version for r in all_rates), default=0) + 1
        day_before = start - timedelta(days=1)
        for r in all_rates:
            if not r.is_active:
                continue
            if r.effective_from >= start:
                # Сетка, запланированная на эту же или более позднюю дату, — заменяется.
                r.is_active = False
            elif r.effective_to is None or r.effective_to >= start:
                r.effective_to = day_before
                if day_before < today:
                    r.is_active = False
        for row in rows:
            db.add(CarrierTariffRate(
                service_id=service_id,
                zone=row["zone"],
                weight_from_kg=Decimal(row["weight_from_kg"]),
                weight_to_kg=Decimal(row["weight_to_kg"]) if row["weight_to_kg"] is not None else None,
                base_price=Decimal(row["base_price"]),
                per_unit_price=Decimal(row["per_unit_price"]) if row["per_unit_price"] is not None else None,
                per_unit_weight_kg=(
                    Decimal(row["per_unit_weight_kg"]) if row["per_unit_weight_kg"] is not None else None
                ),
                currency="KZT",
                eta_days_min=row["eta_days_min"],
                eta_days_max=row["eta_days_max"],
                version=next_version,
                effective_from=start,
                effective_to=None,
                is_active=True,
            ))
        db.flush()

    @staticmethod
    def _invalidate() -> None:
        from app.modules.carriers.tariff_grids import invalidate_tariff_grids

        invalidate_tariff_grids()

    # ── Уведомления ───────────────────────────────────────────────────────────

    def _notify_staff(self, db: Session, req: TariffChangeRequest, carrier: Carrier, service: CarrierService) -> None:
        from app.modules.identity.models import Role, RoleCode, User
        from app.modules.notifications.repository import NotificationsRepository

        repo = NotificationsRepository()
        staff = db.scalars(select(User.id).join(User.role).where(
            Role.code.in_((RoleCode.ADMIN, RoleCode.OPERATOR)), User.is_active.is_(True))).all()
        for uid in staff:
            # Уведомления админам — на русском (как остальные служебные).
            repo.create(
                db, user_id=uid, type="tariff_request",
                title=f"Заявка на тариф: {carrier.name}",
                body=f"Услуга «{service.name}», с {req.effective_from:%d.%m.%Y}. Требуется решение.",
                link_url=f"/dashboard/admin/carriers/{carrier.id}/tariff-requests",
            )

    def _notify_carrier(self, db: Session, req: TariffChangeRequest) -> None:
        from app.modules.identity.models import CarrierProfile
        from app.modules.notifications.repository import NotificationsRepository

        repo = NotificationsRepository()
        users = db.scalars(select(CarrierProfile.user_id).where(CarrierProfile.carrier_id == req.carrier_id)).all()
        n = req.id
        if req.status == REJECTED:
            title = Bi(f"Заявка на тариф #{n} отклонена", f"#{n} тариф өтінімі қабылданбады")
            body = Bi(f"Причина: {req.admin_comment}", f"Себебі: {req.admin_comment}")
        else:
            d = f"{req.applied_from:%d.%m.%Y}"
            changed = req.status == APPROVED_WITH_CHANGES
            title = Bi(
                f"Заявка на тариф #{n} одобрена" + (" с правками" if changed else ""),
                f"#{n} тариф өтінімі мақұлданды" + (" (түзетулермен)" if changed else ""),
            )
            body = Bi(f"Новые тарифы действуют с {d}.", f"Жаңа тарифтер {d} бастап қолданылады.")
        for uid in users:
            repo.create(db, user_id=uid, type="tariff_request", title=title, body=body,
                        link_url="/dashboard/carrier/tariffs")
