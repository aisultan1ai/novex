"""«Несколько отправлений» — админка: пакеты, чек пакета, одобрение / отклонение разом."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.db import get_db
from app.core.dependencies import require_admin_or_operator
from app.core.exceptions import NotFoundError, ValidationError
from app.core.storage import get_storage
from app.modules.audit.service import AuditService
from app.modules.batches.models import OrderBatch
from app.modules.batches.service import BatchesService
from app.modules.identity.models import User
from app.modules.orders.models import OrderDraft
from app.modules.payments.transaction_models import PaymentProof, PaymentTransaction

router = APIRouter(prefix="/admin/batches", tags=["admin:batches"])
_svc = BatchesService()
_audit = AuditService()


class RejectPayload(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


def _client(user: User | None) -> str:
    if user is None:
        return ""
    company = user.customer_profile.company_name if user.customer_profile else None
    return company or user.full_name or user.email


def _latest_proof(db: Session, batch_id: int) -> dict | None:
    proof = db.scalar(
        select(PaymentProof)
        .join(PaymentTransaction, PaymentTransaction.id == PaymentProof.payment_id)
        .join(OrderDraft, OrderDraft.id == PaymentTransaction.order_id)
        .where(OrderDraft.batch_id == batch_id)
        .order_by(PaymentProof.created_at.desc(), PaymentProof.id.desc())
    )
    if proof is None:
        return None
    return {
        "file_url": get_storage().get_file_url(proof.file_url),
        "file_name": proof.file_name,
        "comment": proof.comment,
        "uploaded_at": proof.created_at.isoformat() if proof.created_at else None,
    }


@router.get("", summary="Пакеты отправлений")
def list_batches(
    state: Literal["payment_under_review", "all"] = Query(default="payment_under_review"),
    db: Session = Depends(get_db),
    _=Depends(require_admin_or_operator),
) -> list[dict]:
    if state == "payment_under_review":
        ids = db.scalars(
            select(OrderDraft.batch_id)
            .where(OrderDraft.batch_id.is_not(None), OrderDraft.status == "payment_under_review")
            .distinct()
        ).all()
        batches = db.scalars(select(OrderBatch).where(OrderBatch.id.in_(ids or [0])).order_by(OrderBatch.id)).all()
    else:
        batches = db.scalars(select(OrderBatch).order_by(OrderBatch.id.desc()).limit(200)).all()
    users = {
        u.id: u
        for u in db.scalars(
            select(User).options(joinedload(User.customer_profile))
            .where(User.id.in_({b.user_id for b in batches} or {0}))
        ).all()
    }
    out = []
    for b in batches:
        r = _svc.to_response(db, b, admin=True)
        out.append({
            "id": b.id,
            "client": _client(users.get(b.user_id)),
            "user_id": b.user_id,
            "orders_count": b.orders_count,
            "total_amount": str(b.total_amount),
            "amount_due": str(r.amount_due),
            "currency": b.currency,
            "state": r.state,
            "payment_reference": b.payment_reference,
            "created_at": b.created_at.isoformat(),
        })
    return out


@router.get("/{batch_id}", summary="Пакет отправлений (админ)")
def get_batch(batch_id: int, db: Session = Depends(get_db), _=Depends(require_admin_or_operator)) -> dict:
    batch = db.get(OrderBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "Пакет не найден.")
    user = db.scalar(select(User).options(joinedload(User.customer_profile)).where(User.id == batch.user_id))
    return {
        **_svc.to_response(db, batch, admin=True).model_dump(mode="json"),
        "client": _client(user),
        "user_id": batch.user_id,
        "proof": _latest_proof(db, batch_id),
    }


@router.post("/{batch_id}/approve", summary="Подтвердить оплату пакета")
def approve(batch_id: int, db: Session = Depends(get_db), admin: User = Depends(require_admin_or_operator)) -> dict:
    try:
        count = _svc.admin_approve(db, batch_id=batch_id, admin_id=admin.id)
    except NotFoundError as exc:
        raise HTTPException(404, str(exc))
    except ValidationError as exc:
        raise HTTPException(400, str(exc))
    _audit.log(db, actor=admin, action="batch.approve", resource_type="batch", resource_id=batch_id,
               new_value={"orders": count})
    db.commit()
    return {"approved": count}


@router.post("/{batch_id}/reject", summary="Отклонить чек пакета")
def reject(
    batch_id: int,
    payload: RejectPayload,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin_or_operator),
) -> dict:
    try:
        count = _svc.admin_reject(db, batch_id=batch_id, admin_id=admin.id, reason=payload.reason)
    except NotFoundError as exc:
        raise HTTPException(404, str(exc))
    except ValidationError as exc:
        raise HTTPException(400, str(exc))
    _audit.log(db, actor=admin, action="batch.reject", resource_type="batch", resource_id=batch_id,
               new_value={"orders": count, "reason": payload.reason})
    db.commit()
    return {"rejected": count}
