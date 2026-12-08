"""Вход мобильного приложения (задача B1, ТЗ приложения 5.2).

Аккаунты общие с сайтом, но сессии свои: токены в теле ответа (cookie
приложение не использует), refresh-токен привязан к device_id, живёт 30 дней
и меняется при каждом обновлении. Авторизация сайта (/auth/*) не меняется.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.limiter import limiter
from app.core.security import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    consume_mobile_refresh_token,
    create_access_token,
    create_mobile_refresh_token,
    get_token_version,
    revoke_mobile_refresh_token,
)
from app.modules.devices.repository import DevicesRepository
from app.modules.identity.models import RoleCode
from app.modules.identity.repository import IdentityRepository
from app.modules.identity.schemas import (
    LoginRequest,
    MobileLoginRequest,
    MobileLoginResponse,
    MobileLogoutRequest,
    MobileRefreshRequest,
    MobileTokenPair,
)
from app.modules.identity.service import IdentityService

router = APIRouter(prefix="/mobile/auth", tags=["mobile-auth"])
identity_service = IdentityService()
identity_repository = IdentityRepository()
devices_repository = DevicesRepository()

_INVALID_REFRESH = "Сессия истекла. Войдите в аккаунт снова."


@router.post(
    "/login",
    response_model=MobileLoginResponse,
    summary="Вход в приложение: access- и refresh-токен в ответе",
)
@limiter.limit("10/minute")
def mobile_login(
    request: Request,
    payload: MobileLoginRequest,
    db: Session = Depends(get_db),
) -> MobileLoginResponse:
    result = identity_service.authenticate_user(
        db, LoginRequest(email=payload.email, password=payload.password)
    )
    refresh = create_mobile_refresh_token(int(result.profile.user_id), payload.device_id)
    return MobileLoginResponse(
        access_token=result.access_token,
        refresh_token=refresh,
        expires_in=result.expires_in,
        profile=result.profile,
    )


@router.post(
    "/refresh",
    response_model=MobileTokenPair,
    summary="Новая пара токенов; старый refresh-токен сразу перестаёт работать",
)
@limiter.limit("30/minute")
def mobile_refresh(
    request: Request,
    payload: MobileRefreshRequest,
    db: Session = Depends(get_db),
) -> MobileTokenPair:
    user_id = consume_mobile_refresh_token(payload.refresh_token, payload.device_id)
    if user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_INVALID_REFRESH)

    user = identity_repository.get_user_by_id(db, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_INVALID_REFRESH)

    role_code = user.role.code.value if user.role else RoleCode.CUSTOMER.value
    access = create_access_token(
        {"sub": str(user.id), "role": role_code, "ver": get_token_version(user.id)}
    )
    return MobileTokenPair(
        access_token=access,
        refresh_token=create_mobile_refresh_token(user.id, payload.device_id),
        expires_in=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Выход только с этого устройства; push на него больше не приходят",
)
@limiter.limit("30/minute")
def mobile_logout(
    request: Request,
    payload: MobileLogoutRequest,
    db: Session = Depends(get_db),
) -> Response:
    user_id = revoke_mobile_refresh_token(payload.refresh_token, payload.device_id)
    if user_id is not None:
        devices_repository.delete_for_device(db, user_id=user_id, device_id=payload.device_id)
        db.commit()
    # Повторный выход или истёкший токен — тоже успех: на устройстве сессии больше нет.
    return Response(status_code=status.HTTP_204_NO_CONTENT)
