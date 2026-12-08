"""Устройства мобильного приложения для push (задача B2).

Приложение регистрирует токен Expo Push после входа (если клиент разрешил
уведомления) и удаляет его при выходе. Одно устройство — один владелец:
если на телефоне вошёл другой клиент, устройство переходит к нему.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.dependencies import get_current_user_id
from app.core.limiter import limiter
from app.modules.devices.repository import DevicesRepository
from app.modules.devices.schemas import DeviceRegisterRequest, DeviceResponse

router = APIRouter(prefix="/devices", tags=["devices"])
_repo = DevicesRepository()


@router.post("", response_model=DeviceResponse, summary="Зарегистрировать устройство для push")
@limiter.limit("20/minute")
def register_device(
    request: Request,
    payload: DeviceRegisterRequest,
    current_user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
) -> DeviceResponse:
    device = _repo.upsert(
        db,
        user_id=current_user_id,
        device_id=payload.device_id,
        token=payload.token,
        platform=payload.platform,
        app_version=payload.app_version,
    )
    db.commit()
    return DeviceResponse(device_id=device.device_id, platform=device.platform)


@router.delete(
    "/{device_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Отключить push на устройстве",
)
@limiter.limit("20/minute")
def unregister_device(
    request: Request,
    device_id: str,
    current_user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
) -> Response:
    # Идемпотентно: чужое или уже удалённое устройство — тоже 204.
    _repo.delete_for_device(db, user_id=current_user_id, device_id=device_id)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
