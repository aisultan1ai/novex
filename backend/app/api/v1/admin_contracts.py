"""Админка: договоры клиентов и расчёты по ним (начисления, закрытие пачкой, Excel)."""

from __future__ import annotations

import math
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.db import get_db
from app.core.dependencies import require_admin, require_admin_or_operator
from app.core.excel import MAX_EXPORT_ROWS, build_xlsx_response, fmt_dt
from app.core.exceptions import ValidationError
from app.modules.audit.service import AuditService
from app.modules.contracts.models import (
    CHARGE_CANCELLED,
    CHARGE_PAID,
    CHARGE_REFUND_PENDING,
    CHARGE_UNPAID,
    ContractCharge,
    ContractSettlement,
    CustomerContract,
)
from app.modules.contracts.service import ChargeFilter, ContractInput, ContractsService
from app.modules.identity.models import RoleCode, User
from app.modules.orders.models import OrderDraft
from app.modules.shipments.models import Shipment

router = APIRouter(prefix="/admin/contracts", tags=["admin:contracts"])
_svc = ContractsService()
_audit = AuditService()

ChargeStatus = Literal["unpaid", "paid", "cancelled", "refund_pending"]

_STATUS_RU = {
    CHARGE_UNPAID: "Не оплачено",
    CHARGE_PAID: "Оплачено",
    CHARGE_CANCELLED: "Аннулировано (заказ отменён)",
    CHARGE_REFUND_PENDING: "К возврату (заказ отменён после оплаты)",
}


class ContractPayload(BaseModel):
    contract_number: str = Field(min_length=1, max_length=100)
    contract_date: date
    valid_until: date | None = None
    payment_terms_days: int | None = Field(default=None, ge=0, le=365)
    status: Literal["active", "suspended"] = "active"
    comment: str | None = Field(default=None, max_length=2000)


class SettlementPayload(BaseModel):
    user_id: int
    charge_ids: list[int] = Field(min_length=1, max_length=5000)
    paid_on: date
    payment_reference: str | None = Field(default=None, max_length=100)
    comment: str | None = Field(default=None, max_length=2000)
    period_from: date | None = None
    period_to: date | None = None


def _customer_or_404(db: Session, user_id: int) -> User:
    user = db.scalar(
        select(User).options(joinedload(User.role), joinedload(User.customer_profile)).where(User.id == user_id)
    )
    if user is None or user.role.code != RoleCode.CUSTOMER:
        raise HTTPException(404, "Клиент не найден")
    return user


def _client_label(user: User | None) -> str:
    if user is None:
        return ""
    company = user.customer_profile.company_name if user.customer_profile else None
    return company or user.full_name or user.email


def _contract_out(db: Session, contract: CustomerContract) -> dict:
    debt, count = _svc.debt(db, contract.user_id)
    return {
        **ContractsService.to_dict(contract),
        "usable": _svc.usable_contract(db, contract.user_id) is not None,
        "debt": str(debt),
        "debt_count": count,
    }


# ── Договоры ──────────────────────────────────────────────────────────────────


@router.get("", summary="Клиенты с договором и их задолженность")
def list_contracts(
    db: Session = Depends(get_db),
    _=Depends(require_admin_or_operator),
) -> list[dict]:
    contracts = db.scalars(select(CustomerContract).order_by(CustomerContract.contract_date.desc())).all()
    users = {
        u.id: u
        for u in db.scalars(
            select(User).options(joinedload(User.customer_profile))
            .where(User.id.in_([c.user_id for c in contracts] or [0]))
        ).all()
    }
    return [
        {
            **_contract_out(db, c),
            "client": _client_label(users.get(c.user_id)),
            "email": getattr(users.get(c.user_id), "email", ""),
        }
        for c in contracts
    ]


@router.get("/customers/{user_id}", summary="Договор клиента")
def get_customer_contract(
    user_id: int,
    db: Session = Depends(get_db),
    _=Depends(require_admin_or_operator),
) -> dict:
    _customer_or_404(db, user_id)
    contract = _svc.get_contract(db, user_id)
    return {"contract": _contract_out(db, contract) if contract else None}


@router.put("/customers/{user_id}", summary="Включить / изменить договор клиента")
def upsert_customer_contract(
    user_id: int,
    payload: ContractPayload,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    _customer_or_404(db, user_id)
    try:
        contract, old = _svc.upsert_contract(
            db, user_id=user_id, data=ContractInput(**payload.model_dump()), admin_id=admin.id
        )
    except ValidationError as exc:
        raise HTTPException(400, str(exc))
    _audit.log(
        db,
        actor=admin,
        action="contract.update" if old else "contract.create",
        resource_type="contract",
        resource_id=contract.id,
        old_value=old,
        new_value=ContractsService.to_dict(contract),
    )
    db.commit()
    db.refresh(contract)
    return {"contract": _contract_out(db, contract)}


# ── Начисления ────────────────────────────────────────────────────────────────


def _charge_rows(db: Session, charges: list[ContractCharge]) -> list[dict]:
    order_ids = [c.order_id for c in charges]
    orders = {o.id: o for o in db.scalars(select(OrderDraft).where(OrderDraft.id.in_(order_ids or [0]))).all()}
    shipments = {
        s.order_draft_id: s
        for s in db.scalars(select(Shipment).where(Shipment.order_draft_id.in_(order_ids or [0]))).all()
    }
    users = {
        u.id: u
        for u in db.scalars(
            select(User).options(joinedload(User.customer_profile))
            .where(User.id.in_({c.user_id for c in charges} or {0}))
        ).all()
    }
    rows = []
    for c in charges:
        o = orders.get(c.order_id)
        s = shipments.get(c.order_id)
        rows.append({
            "id": c.id,
            "order_id": c.order_id,
            "user_id": c.user_id,
            "client": _client_label(users.get(c.user_id)),
            "created_at": c.created_at,
            "amount": c.amount,
            "currency": c.currency,
            "status": c.status,
            "settlement_id": c.settlement_id,
            "paid_at": c.paid_at,
            "route": f"{o.from_city_snapshot} → {o.to_city_snapshot}" if o else "",
            "carrier": o.carrier_name_snapshot if o else "",
            "order_status": o.status if o else "",
            "tracking_number": s.tracking_number if s else None,
        })
    return rows


def _filter(user_id, date_from, date_to, status) -> ChargeFilter:
    if date_from and date_to and date_from > date_to:
        raise HTTPException(400, "Дата «с» позже даты «по»")
    return ChargeFilter(user_id=user_id, date_from=date_from, date_to=date_to, status=status)


@router.get("/charges", summary="Начисления по договорам")
def list_charges(
    user_id: int | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    status: ChargeStatus | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
    _=Depends(require_admin_or_operator),
) -> dict:
    items, total, totals = _svc.list_charges(db, _filter(user_id, date_from, date_to, status), page=page, size=size)
    rows = _charge_rows(db, items)
    for r in rows:
        r["created_at"] = r["created_at"].isoformat()
        r["paid_at"] = r["paid_at"].isoformat() if r["paid_at"] else None
        r["amount"] = str(r["amount"])
    return {
        "items": rows,
        "total": total,
        "page": page,
        "size": size,
        "pages": math.ceil(total / size) if total else 1,
        "totals": {k: str(v) for k, v in totals.items()},
    }


_EXPORT_HEADERS = [
    "Дата", "Заказ №", "Клиент", "Маршрут", "Перевозчик", "Трек-номер",
    "Сумма", "Валюта", "Статус", "Закрытие №", "Оплачено",
]


@router.get("/charges/export", summary="Выгрузка начислений в Excel")
def export_charges(
    user_id: int | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    status: ChargeStatus | None = Query(default=None),
    db: Session = Depends(get_db),
    _=Depends(require_admin_or_operator),
):
    charges = _svc.all_charges(db, _filter(user_id, date_from, date_to, status), limit=MAX_EXPORT_ROWS + 1)
    if not charges:
        raise HTTPException(422, "По этим фильтрам нет начислений для выгрузки")
    if len(charges) > MAX_EXPORT_ROWS:
        raise HTTPException(422, f"Слишком много данных для экспорта (>{MAX_EXPORT_ROWS} строк). Сузьте период.")
    rows = [
        [
            fmt_dt(r["created_at"]), r["order_id"], r["client"], r["route"], r["carrier"],
            r["tracking_number"] or "", float(r["amount"]), r["currency"],
            _STATUS_RU.get(r["status"], r["status"]), r["settlement_id"] or "", fmt_dt(r["paid_at"]),
        ]
        for r in _charge_rows(db, charges)
    ]
    unpaid = sum(float(c.amount) for c in charges if c.status == CHARGE_UNPAID)
    total_row: list = [None] * len(_EXPORT_HEADERS)
    total_row[0] = f"Итого: {len(charges)}"
    total_row[5] = "Не оплачено:"
    total_row[6] = unpaid
    return build_xlsx_response(
        filename_base="contract_charges",
        sheet_name="Расчёты по договорам",
        headers=_EXPORT_HEADERS,
        rows=rows,
        money_cols=[7],
        datetime_cols=[1, 11],
        total_row=total_row,
    )


# ── Закрытие долга пачкой ─────────────────────────────────────────────────────


def _settlement_out(s: ContractSettlement) -> dict:
    return {
        "id": s.id,
        "user_id": s.user_id,
        "period_from": s.period_from.isoformat() if s.period_from else None,
        "period_to": s.period_to.isoformat() if s.period_to else None,
        "total_amount": str(s.total_amount),
        "currency": s.currency,
        "charges_count": s.charges_count,
        "payment_reference": s.payment_reference,
        "paid_on": s.paid_on.isoformat(),
        "comment": s.comment,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }


@router.post("/settlements", status_code=201, summary="Отметить начисления оплаченными (пачкой)")
def create_settlement(
    payload: SettlementPayload,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    _customer_or_404(db, payload.user_id)
    try:
        settlement = _svc.settle(db, admin_id=admin.id, **payload.model_dump())
    except ValidationError as exc:
        raise HTTPException(400, str(exc))
    _audit.log(
        db,
        actor=admin,
        action="contract.settle",
        resource_type="contract_settlement",
        resource_id=settlement.id,
        new_value=_settlement_out(settlement) | {"charge_ids": sorted(set(payload.charge_ids))},
    )
    db.commit()
    db.refresh(settlement)
    return _settlement_out(settlement)


@router.get("/settlements", summary="Закрытия долга")
def list_settlements(
    user_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    _=Depends(require_admin_or_operator),
) -> list[dict]:
    return [_settlement_out(s) for s in _svc.list_settlements(db, user_id)]
