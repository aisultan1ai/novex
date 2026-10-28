"""Клиент по договору: свой договор и задолженность, оплата заказа по договору."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.dependencies import get_current_user_id, require_verified_email
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.i18n import translate
from app.core.limiter import limiter
from app.modules.contracts.service import ContractsService
from app.modules.payments.payment_service import publish_dispatch

router = APIRouter(tags=["contracts"])
_svc = ContractsService()


@router.get("/contracts/me", summary="Мой договор и задолженность")
def my_contract(
    current_user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
) -> dict:
    contract = _svc.get_contract(db, current_user_id)
    if contract is None:
        return {"contract": None, "usable": False, "debt": "0.00", "debt_count": 0}
    debt, count = _svc.debt(db, current_user_id)
    return {
        "contract": ContractsService.to_dict(contract),
        "usable": _svc.usable_contract(db, current_user_id) is not None,
        "debt": str(debt),
        "debt_count": count,
    }


@router.post("/payments/orders/{draft_id}/pay-by-contract", summary="Оформить заказ по договору")
@limiter.limit("10/minute")
def pay_by_contract(
    request: Request,
    draft_id: int,
    current_user_id: int = Depends(get_current_user_id),
    _verified=Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> dict:
    try:
        order, dispatch_job = _svc.pay_by_contract(db, user_id=current_user_id, order_id=draft_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    publish_dispatch(order, dispatch_job)
    return {
        "order_id": order.id,
        "status": order.status,
        "message": translate("Заказ оформлен по договору и передан в отправку."),
    }
