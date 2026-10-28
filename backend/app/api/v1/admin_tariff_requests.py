"""Админка: заявки перевозчиков на изменение тарифа — одобрить / с правками / отклонить."""

from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.v1.carrier_tariff_requests import request_out
from app.core.db import get_db
from app.core.dependencies import require_admin, require_admin_or_operator
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.modules.audit.service import AuditService
from app.modules.carriers.models import Carrier
from app.modules.identity.models import User
from app.modules.tariff_requests.service import TariffRequestsService

router = APIRouter(prefix="/admin/tariff-requests", tags=["admin:tariff-requests"])
_svc = TariffRequestsService()
_audit = AuditService()


class ApprovePayload(BaseModel):
    # rows — сетка с правками админа; не передана — применяется предложенная.
    rows: list[dict] | None = Field(default=None, max_length=500)
    effective_from: date | None = None
    comment: str | None = Field(default=None, max_length=2000)
    # Сетку меняли после подачи заявки — админ видел различия и всё равно применяет.
    force: bool = False


class RejectPayload(BaseModel):
    comment: str = Field(min_length=3, max_length=2000)


def _out(db: Session, r) -> dict:
    carrier = db.get(Carrier, r.carrier_id)
    return {
        **request_out(db, r),
        "carrier_name": carrier.name if carrier else "",
        # Для «было → стало» и предупреждения о конфликте — сетка, действующая сейчас.
        "current_rows": _svc.current_grid(db, r.service_id) if r.status == "pending" else None,
        "conflict": _svc.has_conflict(db, r) if r.status == "pending" else False,
    }


@router.get("", summary="Заявки на тарифы")
def list_requests(
    status: Literal["pending", "approved", "approved_with_changes", "rejected", "withdrawn"] | None = Query(
        default=None
    ),
    carrier_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    _=Depends(require_admin_or_operator),
) -> list[dict]:
    return [_out(db, r) for r in _svc.list_requests(db, carrier_id=carrier_id, status=status)]


@router.get("/count", summary="Сколько заявок ждут решения")
def pending_count(db: Session = Depends(get_db), _=Depends(require_admin_or_operator)) -> dict:
    return {"pending": _svc.pending_count(db)}


@router.post("/{request_id}/approve", summary="Одобрить заявку (можно с правками)")
def approve(
    request_id: int,
    payload: ApprovePayload,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    try:
        r = _svc.approve(
            db, request_id=request_id, admin_id=admin.id, rows=payload.rows,
            effective_from=payload.effective_from, comment=payload.comment, force=payload.force,
        )
    except NotFoundError as exc:
        raise HTTPException(404, str(exc))
    except ConflictError as exc:
        raise HTTPException(409, str(exc))
    except ValidationError as exc:
        raise HTTPException(400, str(exc))
    _audit.log(db, actor=admin, action="tariff_request.approve", resource_type="tariff_request", resource_id=r.id,
               new_value={"status": r.status,
                          "applied_from": r.applied_from.isoformat() if r.applied_from else None,
                          "rows": len(r.applied_rows or [])})
    db.commit()
    return _out(db, r)


@router.post("/{request_id}/reject", summary="Отклонить заявку")
def reject(
    request_id: int,
    payload: RejectPayload,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    try:
        r = _svc.reject(db, request_id=request_id, admin_id=admin.id, comment=payload.comment)
    except NotFoundError as exc:
        raise HTTPException(404, str(exc))
    except ValidationError as exc:
        raise HTTPException(400, str(exc))
    _audit.log(db, actor=admin, action="tariff_request.reject", resource_type="tariff_request", resource_id=r.id,
               new_value={"comment": r.admin_comment})
    db.commit()
    return _out(db, r)
