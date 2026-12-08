"""«Несколько отправлений» — клиент: расчёт, создание пакета, оплата, Excel."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.db import get_async_db, get_db
from app.core.dependencies import get_current_user_id, require_verified_email
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.core.i18n import translate
from app.core.limiter import limiter
from app.core.storage import MAX_FILE_SIZE, get_storage
from app.modules.batches import excel
from app.modules.batches.schemas import (
    BatchBankDetails,
    BatchBankTransferResponse,
    BatchCreateRequest,
    BatchListItem,
    BatchPaymentResult,
    BatchQuoteRequest,
    BatchQuoteResponse,
    BatchResponse,
)
from app.modules.batches.service import BatchesService
from app.modules.payments.payment_service import PaymentService, publish_dispatch

router = APIRouter(prefix="/batches", tags=["batches"])
_svc = BatchesService()
_payments = PaymentService()


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(404, str(exc))
    if isinstance(exc, ForbiddenError):
        return HTTPException(403, str(exc))
    if isinstance(exc, ConflictError):
        return HTTPException(409, str(exc))
    return HTTPException(400, str(exc))


# ── Excel ─────────────────────────────────────────────────────────────────────


@router.get("/template.xlsx", summary="Шаблон Excel для нескольких отправлений")
def download_template(_user_id: int = Depends(get_current_user_id)) -> Response:
    return Response(
        content=excel.build_template(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="novex_shipments_template.xlsx"'},
    )


@router.post("/parse-excel", summary="Разобрать заполненный шаблон Excel")
@limiter.limit("20/minute")
def parse_excel(
    request: Request,
    file: UploadFile = File(...),
    _user_id: int = Depends(get_current_user_id),
) -> dict:
    content = file.file.read(excel.MAX_FILE_BYTES + 1)
    if len(content) > excel.MAX_FILE_BYTES:
        raise HTTPException(413, "Файл слишком большой (максимум 1 МБ)")
    try:
        return {"rows": excel.parse(content)}
    except excel.ExcelFormatError as exc:
        raise HTTPException(422, str(exc))


# ── Расчёт и создание ─────────────────────────────────────────────────────────


@router.post("/quote", response_model=BatchQuoteResponse, summary="Пакетный расчёт тарифов")
@limiter.limit("10/minute")
async def quote_batch(
    request: Request,
    payload: BatchQuoteRequest,
    _user_id: int = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_async_db),
) -> BatchQuoteResponse:
    result = await _svc.quote(db, payload)
    for row in result.rows:
        if row.error:
            row.error = translate(row.error)
    return result


@router.post("", response_model=BatchResponse, status_code=201, summary="Оформить несколько отправлений")
@limiter.limit("5/minute")
def create_batch(
    request: Request,
    payload: BatchCreateRequest,
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
) -> BatchResponse:
    try:
        batch = _svc.create(db, user_id=user_id, req=payload)
    except (NotFoundError, ForbiddenError, ConflictError, ValidationError) as exc:
        raise _http(exc)
    return _svc.to_response(db, batch)


@router.get("", response_model=list[BatchListItem], summary="Мои пакеты отправлений")
def list_batches(user_id: int = Depends(get_current_user_id), db: Session = Depends(get_db)) -> list[BatchListItem]:
    return _svc.list_for_user(db, user_id)


@router.get("/{batch_id}", response_model=BatchResponse, summary="Пакет отправлений")
def get_batch(
    batch_id: int,
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
) -> BatchResponse:
    try:
        return _svc.to_response(db, _svc.get_owned(db, user_id=user_id, batch_id=batch_id))
    except NotFoundError as exc:
        raise _http(exc)


# ── Оплата ────────────────────────────────────────────────────────────────────


@router.post(
    "/{batch_id}/initiate-bank-transfer",
    response_model=BatchBankTransferResponse,
    summary="Оплатить пакет одним переводом",
)
@limiter.limit("10/minute")
def initiate_bank_transfer(
    request: Request,
    batch_id: int,
    user_id: int = Depends(get_current_user_id),
    _verified=Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> BatchBankTransferResponse:
    try:
        info = _svc.initiate_bank_transfer(db, user_id=user_id, batch_id=batch_id)
    except (NotFoundError, ValidationError) as exc:
        raise _http(exc)
    details = _payments.get_bank_details(db)
    reference = info.batch.payment_reference
    return BatchBankTransferResponse(
        payment_reference=reference,
        amount=info.amount_due,
        currency=info.batch.currency,
        orders_count=len(info.payment_ids),
        bank_details=BatchBankDetails(
            recipient_name=details["recipient_name"],
            bank_name=details["bank_name"],
            iban=details["iban"],
            bin=details["bin"],
            knp=details["knp"],
            bik=details.get("bik", ""),
            kbe=details.get("kbe", ""),
            purpose=f"Оплата доставки по заказам {reference}",
        ),
    )


@router.post(
    "/{batch_id}/upload-proof",
    status_code=201,
    response_model=BatchPaymentResult,
    summary="Загрузить один чек за весь пакет",
)
@limiter.limit("5/minute")
def upload_proof(
    request: Request,
    batch_id: int,
    comment: str | None = Form(default=None),
    file: UploadFile = File(...),
    user_id: int = Depends(get_current_user_id),
    _verified=Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> dict:
    try:
        if not _svc.has_payable_proof_target(db, user_id=user_id, batch_id=batch_id):
            raise ValidationError("В пакете нет заказов, ожидающих оплаты.")
    except (NotFoundError, ValidationError) as exc:
        raise _http(exc)

    if file.size is not None and file.size > MAX_FILE_SIZE:
        raise HTTPException(413, f"Файл слишком большой (максимум {MAX_FILE_SIZE // (1024 * 1024)} МБ)")
    data = file.file.read()
    if len(data) > MAX_FILE_SIZE:
        raise HTTPException(413, f"Файл слишком большой (максимум {MAX_FILE_SIZE // (1024 * 1024)} МБ)")
    try:
        uploaded = get_storage().upload_file(
            file_data=data,
            original_name=file.filename or "proof",
            mime_type=file.content_type or "application/octet-stream",
            folder=f"payment_proofs/batch_{batch_id}",
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception:
        raise HTTPException(500, "Не удалось загрузить файл. Попробуйте ещё раз.")

    try:
        count = _svc.submit_proof(
            db, user_id=user_id, batch_id=batch_id, file_url=uploaded.object_name,
            file_name=uploaded.file_name, file_mime_type=uploaded.file_mime_type,
            file_size=uploaded.file_size, comment=comment,
        )
    except (NotFoundError, ValidationError) as exc:
        raise _http(exc)

    from app.modules.notifications.staff import notify_staff

    first = next((o.id for o in _svc.orders(db, batch_id) if o.status == "payment_under_review"), None)
    if first is not None:
        notify_staff(db, event="payment_proof", order_id=first)
    return {"orders": count, "message": translate("Чек загружен. Оплата отправлена на проверку оператором.")}


@router.post(
    "/{batch_id}/pay-by-contract",
    response_model=BatchPaymentResult,
    summary="Оформить пакет по договору",
)
@limiter.limit("5/minute")
def pay_by_contract(
    request: Request,
    batch_id: int,
    user_id: int = Depends(get_current_user_id),
    _verified=Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> dict:
    try:
        done = _svc.pay_by_contract(db, user_id=user_id, batch_id=batch_id)
    except (NotFoundError, ConflictError, ValidationError) as exc:
        raise _http(exc)
    for order, job in done:
        publish_dispatch(order, job)
    return {"orders": len(done), "message": translate("Заказ оформлен по договору и передан в отправку.")}
