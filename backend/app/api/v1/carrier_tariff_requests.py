"""Портал перевозчика: заявки на изменение тарифной сетки."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.dependencies import get_current_carrier_id, require_carrier
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.limiter import limiter
from app.modules.carriers.models import CarrierService
from app.modules.identity.models import User
from app.modules.tariff_requests import excel
from app.modules.tariff_requests.models import TariffChangeRequest
from app.modules.tariff_requests.service import LIVE_PRICED_CARRIERS, TariffRequestsService

router = APIRouter(prefix="/carrier/tariff-requests", tags=["carrier-portal"])
_svc = TariffRequestsService()


class CreatePayload(BaseModel):
    service_id: int
    effective_from: date
    rows: list[dict] = Field(min_length=1, max_length=500)
    comment: str | None = Field(default=None, max_length=2000)


def request_out(db: Session, r: TariffChangeRequest) -> dict:
    service = db.get(CarrierService, r.service_id)
    return {
        "id": r.id,
        "carrier_id": r.carrier_id,
        "service_id": r.service_id,
        "service_name": service.name if service else "",
        "status": r.status,
        "base_rows": r.base_rows,
        "proposed_rows": r.proposed_rows,
        "applied_rows": r.applied_rows,
        "effective_from": r.effective_from.isoformat(),
        "applied_from": r.applied_from.isoformat() if r.applied_from else None,
        "carrier_comment": r.carrier_comment,
        "admin_comment": r.admin_comment,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "reviewed_at": r.reviewed_at.isoformat() if r.reviewed_at else None,
    }


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(404, str(exc))
    if isinstance(exc, ConflictError):
        return HTTPException(409, str(exc))
    return HTTPException(400, str(exc))


@router.get("/settings", summary="Можно ли подавать заявки и действующие сетки услуг")
def settings(
    db: Session = Depends(get_db),
    carrier_id: int = Depends(get_current_carrier_id),
    _: User = Depends(require_carrier),
) -> dict:
    from app.modules.carriers.models import Carrier

    carrier = db.get(Carrier, carrier_id)
    return {
        # CSE / Exline: цены из их API — заявки на тариф для них не имеют смысла.
        "can_request": carrier is not None and carrier.code.lower() not in LIVE_PRICED_CARRIERS,
    }


@router.get("/current", summary="Действующая сегодня сетка услуги")
def current_grid(
    service_id: int = Query(...),
    db: Session = Depends(get_db),
    carrier_id: int = Depends(get_current_carrier_id),
    _: User = Depends(require_carrier),
) -> dict:
    service = db.get(CarrierService, service_id)
    if service is None or service.carrier_id != carrier_id:
        raise HTTPException(404, "Услуга не найдена")
    return {"rows": _svc.current_grid(db, service_id)}


@router.get("", summary="Мои заявки на тариф")
def list_requests(
    db: Session = Depends(get_db),
    carrier_id: int = Depends(get_current_carrier_id),
    _: User = Depends(require_carrier),
) -> list[dict]:
    return [request_out(db, r) for r in _svc.list_requests(db, carrier_id=carrier_id)]


@router.post("", status_code=201, summary="Подать заявку на изменение тарифа")
@limiter.limit("10/minute")
def create_request(
    request: Request,
    payload: CreatePayload,
    db: Session = Depends(get_db),
    carrier_id: int = Depends(get_current_carrier_id),
    user: User = Depends(require_carrier),
) -> dict:
    try:
        r = _svc.create(
            db, carrier_id=carrier_id, user_id=user.id, service_id=payload.service_id, rows=payload.rows,
            effective_from=payload.effective_from, comment=payload.comment,
        )
    except (NotFoundError, ConflictError, ValidationError) as exc:
        raise _http(exc)
    return request_out(db, r)


@router.post("/{request_id}/withdraw", summary="Отозвать заявку")
def withdraw(
    request_id: int,
    db: Session = Depends(get_db),
    carrier_id: int = Depends(get_current_carrier_id),
    _: User = Depends(require_carrier),
) -> dict:
    try:
        return request_out(db, _svc.withdraw(db, carrier_id=carrier_id, request_id=request_id))
    except (NotFoundError, ValidationError) as exc:
        raise _http(exc)


@router.get("/grid.xlsx", summary="Скачать действующую сетку услуги в Excel")
def download_grid(
    service_id: int = Query(...),
    db: Session = Depends(get_db),
    carrier_id: int = Depends(get_current_carrier_id),
    _: User = Depends(require_carrier),
) -> Response:
    service = db.get(CarrierService, service_id)
    if service is None or service.carrier_id != carrier_id:
        raise HTTPException(404, "Услуга не найдена")
    return Response(
        content=excel.build(_svc.current_grid(db, service_id)),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="tariffs_{service.code}.xlsx"'},
    )


@router.post("/parse-excel", summary="Прочитать сетку из Excel")
@limiter.limit("20/minute")
def parse_excel(
    request: Request,
    file: UploadFile = File(...),
    _carrier_id: int = Depends(get_current_carrier_id),
    _: User = Depends(require_carrier),
) -> dict:
    content = file.file.read(excel.MAX_FILE_BYTES + 1)
    if len(content) > excel.MAX_FILE_BYTES:
        raise HTTPException(413, "Файл слишком большой (максимум 1 МБ)")
    try:
        return {"rows": excel.parse(content)}
    except excel.GridExcelError as exc:
        raise HTTPException(422, str(exc))
