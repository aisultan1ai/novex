from __future__ import annotations

from fastapi import Request
from slowapi import Limiter

from app.core.config import get_settings


def _real_ip(request: Request) -> str:
    # nginx sets X-Real-IP to the client IP for all /api/* locations.
    # Fall back to X-Forwarded-For, then to the direct TCP connection address.
    ip = request.headers.get("X-Real-IP")
    if ip:
        return ip
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _authenticated_user_id(request: Request) -> str | None:
    """user_id из действующего access-токена (Bearer или cookie сайта), иначе None.

    Подпись проверяется: поддельный токен не даёт отдельной «корзины» лимита.
    """
    from app.core.security import decode_access_token

    token = request.cookies.get("access_token")
    if not token:
        header = request.headers.get("Authorization", "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() == "bearer" and value:
            token = value.strip()
    if not token:
        return None
    try:
        subject = decode_access_token(token).get("sub")
    except ValueError:
        return None
    return str(subject) if subject is not None else None


def rate_limit_key(request: Request) -> str:
    """Ключ лимита (задача B3): вошедший клиент — по user_id, гость — по IP.

    У мобильных операторов тысячи абонентов выходят в сеть с одного IP (CGNAT):
    общий лимит по IP блокировал бы чужих клиентов друг из-за друга.
    """
    user_id = _authenticated_user_id(request)
    return f"user:{user_id}" if user_id else f"ip:{_real_ip(request)}"


def _get_limiter() -> Limiter:
    settings = get_settings()
    return Limiter(key_func=rate_limit_key, storage_uri=settings.redis_url)


limiter = _get_limiter()
