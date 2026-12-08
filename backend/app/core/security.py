from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from jwt import ExpiredSignatureError, InvalidTokenError

_logger = logging.getLogger(__name__)

JWT_ALGORITHM = "HS256"
# OWASP (2023+) для PBKDF2-HMAC-SHA256 — 600 000 итераций. Число итераций
# хранится в самом хеше, поэтому старые хеши (100 000) по-прежнему проверяются,
# а при следующем входе пароль перехешируется (password_needs_rehash).
PASSWORD_HASH_ITERATIONS = 600_000
_PASSWORD_ALGORITHM = "pbkdf2_sha256"

# Блокировка подбора пароля к одному аккаунту (лимит по IP не спасает от
# перебора с разных адресов): после LOGIN_MAX_FAILURES неудачных попыток вход
# в этот аккаунт закрыт на LOGIN_LOCK_SECONDS. Срок короткий — злоумышленник,
# знающий чужой email, может только ненадолго помешать входу, а восстановление
# пароля работает и во время блокировки.
LOGIN_MAX_FAILURES = 10
LOGIN_LOCK_SECONDS = 15 * 60


def _secret_key() -> str:
    from app.core.config import get_settings
    key = get_settings().secret_key or os.getenv("SECRET_KEY", "")
    if not key:
        raise RuntimeError(
            "SECRET_KEY is not set. "
            'Generate one with: python -c "import secrets; print(secrets.token_hex(32))"'
        )
    return key


def _token_expire_minutes() -> int:
    from app.core.config import get_settings
    return get_settings().access_token_expire_minutes


ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60"))


def get_password_hash(password: str) -> str:
    salt = secrets.token_hex(16)
    password_hash = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt),
        PASSWORD_HASH_ITERATIONS,
    ).hex()
    return f"{_PASSWORD_ALGORITHM}${PASSWORD_HASH_ITERATIONS}${salt}${password_hash}"


def password_needs_rehash(stored_password_hash: str) -> bool:
    """Хеш сделан старым алгоритмом или с меньшим числом итераций."""
    try:
        algorithm, iterations_str, _salt, _hash = stored_password_hash.split("$", 3)
        return algorithm != _PASSWORD_ALGORITHM or int(iterations_str) < PASSWORD_HASH_ITERATIONS
    except ValueError:
        return True


_DUMMY_PASSWORD_HASH: str | None = None


def burn_password_check(plain_password: str) -> None:
    """Та же работа, что у verify_password, для несуществующего email.

    Без этого ответ «нет такого пользователя» приходит в сотни раз быстрее,
    чем «неверный пароль», и по времени ответа можно узнать, зарегистрирован ли email.
    """
    global _DUMMY_PASSWORD_HASH
    if _DUMMY_PASSWORD_HASH is None:
        _DUMMY_PASSWORD_HASH = get_password_hash(secrets.token_urlsafe(16))
    verify_password(plain_password, _DUMMY_PASSWORD_HASH)


def _login_failures_key(email: str) -> str:
    # Хеш вместо email: в ключах Redis не должно быть персональных данных.
    digest = hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()
    return f"login_fail:{digest}"


def login_lock_seconds_left(email: str) -> int:
    """Сколько секунд вход в аккаунт ещё закрыт (0 — открыт)."""
    from app.core.redis import get_redis

    try:
        r = get_redis()
        key = _login_failures_key(email)
        failures = int(r.get(key) or 0)  # type: ignore[arg-type]
        if failures < LOGIN_MAX_FAILURES:
            return 0
        ttl = int(r.ttl(key))  # type: ignore[arg-type]
        return ttl if ttl > 0 else LOGIN_LOCK_SECONDS
    except Exception:
        # Redis недоступен — не запираем всех клиентов, остаётся лимит по IP.
        _logger.warning("Login lock check failed", exc_info=True)
        return 0


def register_login_failure(email: str) -> None:
    from app.core.redis import get_redis

    try:
        r = get_redis()
        key = _login_failures_key(email)
        failures = int(r.incr(key))  # type: ignore[arg-type]
        if failures == 1 or failures >= LOGIN_MAX_FAILURES:
            # Окно считается от первой ошибки; блокировка — от последней.
            r.expire(key, LOGIN_LOCK_SECONDS)
    except Exception:
        _logger.warning("Login failure tracking failed", exc_info=True)


def clear_login_failures(email: str) -> None:
    from app.core.redis import get_redis

    try:
        get_redis().delete(_login_failures_key(email))
    except Exception:
        _logger.warning("Login failure reset failed", exc_info=True)


def verify_password(plain_password: str, stored_password_hash: str) -> bool:
    try:
        algorithm, iterations_str, salt_hex, expected_hash = stored_password_hash.split(
            "$", 3
        )
    except ValueError:
        return False

    if algorithm != _PASSWORD_ALGORITHM:
        return False

    try:
        iterations = int(iterations_str)
    except ValueError:
        return False

    computed_hash = hashlib.pbkdf2_hmac(
        "sha256",
        plain_password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        iterations,
    ).hex()

    return hmac.compare_digest(computed_hash, expected_hash)


def create_access_token(
    subject: dict[str, Any],
    expires_minutes: int | None = None,
) -> str:
    now = datetime.now(UTC)
    expire = now + timedelta(minutes=expires_minutes or _token_expire_minutes())
    payload = {**subject, "iat": now, "exp": expire}
    return jwt.encode(payload, _secret_key(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any]:
    try:
        return jwt.decode(token, _secret_key(), algorithms=[JWT_ALGORITHM])
    except ExpiredSignatureError as exc:
        raise ValueError("Сессия истекла. Войдите в аккаунт снова.") from exc
    except InvalidTokenError as exc:
        raise ValueError("Сессия недействительна. Войдите в аккаунт снова.") from exc


# ---------------------------------------------------------------------------
# Token versioning — enables immediate revocation without a DB migration.
# Version is stored in Redis (key: user:tkver:<user_id>).
# Incrementing the version in Redis invalidates all existing tokens for a user.
# ---------------------------------------------------------------------------

_TOKEN_VER_PREFIX = "user:tkver:"
_REFRESH_PREFIX = "refresh:"
REFRESH_TOKEN_TTL_SECONDS = 7 * 24 * 3600  # 7 days


def get_token_version(user_id: int) -> int:
    """Return the current token version for a user. Defaults to 0.

    When Redis is unavailable we return 0 (fail-open) to avoid locking out
    users whose tokens were created at version 0. Users with revoked tokens
    (version > 0) will be rejected because their token's ver won't match 0 —
    this is the conservative, secure side-effect of the outage.
    """
    try:
        from app.core.redis import get_redis
        val = get_redis().get(f"{_TOKEN_VER_PREFIX}{user_id}")  # type: ignore[union-attr]
        return int(val) if val else 0  # type: ignore[arg-type]
    except Exception:
        _logger.warning(
            "Redis unavailable — token version check skipped for user_id=%s. "
            "Users with invalidated tokens (ver>0) will receive 401 until Redis recovers.",
            user_id,
        )
        return 0


def invalidate_user_tokens(user_id: int) -> None:
    """Invalidate all active tokens for a user by incrementing the version counter."""
    from app.core.redis import get_redis
    get_redis().incr(f"{_TOKEN_VER_PREFIX}{user_id}")


# ---------------------------------------------------------------------------
# Refresh tokens — opaque tokens stored in Redis with 7-day TTL.
# Each token maps to a user_id. Rotation on every use prevents replay.
# ---------------------------------------------------------------------------

def create_refresh_token(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    from app.core.redis import get_redis
    get_redis().setex(f"{_REFRESH_PREFIX}{token}", REFRESH_TOKEN_TTL_SECONDS, str(user_id))
    return token


_CONSUME_SCRIPT = """
local val = redis.call('GET', KEYS[1])
if val then redis.call('DEL', KEYS[1]) end
return val
"""


def consume_refresh_token(token: str) -> int | None:
    """Validate and atomically delete a refresh token. Returns user_id or None if invalid."""
    from app.core.redis import get_redis
    r = get_redis()
    key = f"{_REFRESH_PREFIX}{token}"
    val = r.eval(_CONSUME_SCRIPT, 1, key)
    if val is None:
        return None
    try:
        return int(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def revoke_refresh_token(token: str) -> None:
    from app.core.redis import get_redis
    get_redis().delete(f"{_REFRESH_PREFIX}{token}")


# ---------------------------------------------------------------------------
# Refresh tokens мобильного приложения (/mobile/auth/*, задача B1).
#
# Отличия от сайта: токен приходит в теле, а не в cookie; привязан к device_id;
# живёт 30 дней и продлевается при каждом обновлении. В Redis лежит не сам
# токен, а его SHA-256 — утечка дампа Redis не даёт рабочих токенов.
# Запись: mrefresh:<sha256> → "<user_id>:<token_version>:<device_id>".
# Множество mrefresh:user:<id> — ключи всех устройств пользователя, чтобы
# выйти со всех устройств (удаление аккаунта, смена пароля).
# ---------------------------------------------------------------------------

MOBILE_REFRESH_TTL_SECONDS = 30 * 24 * 3600  # 30 дней (ТЗ приложения 5.2)
_MOBILE_REFRESH_PREFIX = "mrefresh:"
_MOBILE_USER_SET_PREFIX = "mrefresh:user:"


def _mobile_key(token: str) -> str:
    return _MOBILE_REFRESH_PREFIX + hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_mobile_refresh_token(user_id: int, device_id: str) -> str:
    from app.core.redis import get_redis

    token = secrets.token_urlsafe(48)
    key = _mobile_key(token)
    r = get_redis()
    r.setex(key, MOBILE_REFRESH_TTL_SECONDS, f"{user_id}:{get_token_version(user_id)}:{device_id}")
    user_set = f"{_MOBILE_USER_SET_PREFIX}{user_id}"
    r.sadd(user_set, key)
    r.expire(user_set, MOBILE_REFRESH_TTL_SECONDS)
    return token


def _parse_mobile_record(raw: object) -> tuple[int, int, str] | None:
    if not isinstance(raw, str):
        return None
    parts = raw.split(":", 2)
    if len(parts) != 3:
        return None
    try:
        return int(parts[0]), int(parts[1]), parts[2]
    except ValueError:
        return None


def consume_mobile_refresh_token(token: str, device_id: str) -> int | None:
    """Проверить и сразу погасить токен (ротация). Возвращает user_id или None.

    Токен с чужим device_id считаем украденным: он уже погашен и не вернётся.
    Токен, выданный до invalidate_user_tokens (смена роли, удаление аккаунта),
    тоже не принимается — версия в записи не совпадёт с текущей.
    """
    from app.core.redis import get_redis

    r = get_redis()
    key = _mobile_key(token)
    record = _parse_mobile_record(r.eval(_CONSUME_SCRIPT, 1, key))
    if record is None:
        return None
    user_id, version, bound_device = record
    r.srem(f"{_MOBILE_USER_SET_PREFIX}{user_id}", key)
    if not hmac.compare_digest(bound_device, device_id):
        _logger.warning("Mobile refresh token used from another device: user_id=%s", user_id)
        return None
    if version != get_token_version(user_id):
        return None
    return user_id


def revoke_mobile_refresh_token(token: str, device_id: str) -> int | None:
    """Выход с этого устройства. Возвращает user_id, если токен был действующим."""
    from app.core.redis import get_redis

    r = get_redis()
    key = _mobile_key(token)
    record = _parse_mobile_record(r.get(key))
    if record is None or not hmac.compare_digest(record[2], device_id):
        return None
    r.delete(key)
    r.srem(f"{_MOBILE_USER_SET_PREFIX}{record[0]}", key)
    return record[0]


def revoke_all_mobile_refresh_tokens(user_id: int) -> None:
    """Выход на всех устройствах пользователя (удаление аккаунта, смена пароля)."""
    from app.core.redis import get_redis

    r = get_redis()
    user_set = f"{_MOBILE_USER_SET_PREFIX}{user_id}"
    keys = list(r.smembers(user_set) or [])  # type: ignore[arg-type]
    if keys:
        r.delete(*keys)
    r.delete(user_set)
