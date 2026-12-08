"""Вход: хеш паролей (PBKDF2 600 000 итераций, перехеширование при входе),
блокировка подбора пароля к одному аккаунту, одинаковое время ответа."""

from __future__ import annotations

import hashlib
import secrets
from unittest.mock import MagicMock, patch

import pytest

import app.core.redis as _redis_module
from app.core import security
from app.core.exceptions import TooManyRequestsError, UnauthorizedError
from app.modules.identity.schemas import LoginRequest
from app.modules.identity.service import IdentityService
from tests.api.conftest import make_profile

EMAIL = "client@novex.kz"
PASSWORD = "correct-horse-1"


class FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, int] = {}
        self.ttls: dict[str, int] = {}

    def get(self, key):
        return self.kv.get(key)

    def incr(self, key):
        self.kv[key] = self.kv.get(key, 0) + 1
        return self.kv[key]

    def expire(self, key, seconds):
        self.ttls[key] = seconds

    def ttl(self, key):
        return self.ttls.get(key, -1)

    def delete(self, key):
        self.kv.pop(key, None)
        self.ttls.pop(key, None)


@pytest.fixture
def fake_redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(_redis_module, "_client", fake)
    return fake


def _old_hash(password: str, iterations: int = 100_000) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), iterations).hex()
    return f"pbkdf2_sha256${iterations}${salt}${digest}"


def _service(user) -> IdentityService:
    repo = MagicMock()
    repo.get_user_by_email.return_value = user
    svc = IdentityService(repository=repo)
    svc._build_profile_response = MagicMock(return_value=make_profile())  # type: ignore[method-assign]
    return svc


def _user(password_hash: str) -> MagicMock:
    user = MagicMock(id=7, email=EMAIL, is_active=True, password_hash=password_hash)
    user.role = None
    return user


def _login(svc, db, password=PASSWORD):
    with (
        patch("app.modules.identity.service.get_token_version", return_value=0),
        patch("app.modules.identity.service.locale_is_explicit", return_value=False),
    ):
        return svc.authenticate_user(db, LoginRequest(email=EMAIL, password=password))


# ── Хеш ───────────────────────────────────────────────────────────────────────


def test_new_hashes_use_600k_iterations():
    h = security.get_password_hash(PASSWORD)
    assert h.split("$")[1] == "600000"
    assert not security.password_needs_rehash(h)


def test_old_hashes_still_verify_and_need_rehash():
    old = _old_hash(PASSWORD)
    assert security.verify_password(PASSWORD, old)
    assert security.password_needs_rehash(old)
    assert security.password_needs_rehash("garbage")


def test_login_upgrades_old_hash(fake_redis):
    user = _user(_old_hash(PASSWORD))
    db = MagicMock()
    _login(_service(user), db)
    assert user.password_hash.split("$")[1] == "600000"
    assert security.verify_password(PASSWORD, user.password_hash)
    db.commit.assert_called()


def test_login_keeps_fresh_hash(fake_redis):
    fresh = security.get_password_hash(PASSWORD)
    user = _user(fresh)
    _login(_service(user), MagicMock())
    assert user.password_hash == fresh


# ── Блокировка подбора ────────────────────────────────────────────────────────


def test_account_locked_after_repeated_failures(fake_redis):
    svc = _service(_user(security.get_password_hash(PASSWORD)))
    db = MagicMock()
    for _ in range(security.LOGIN_MAX_FAILURES):
        with pytest.raises(UnauthorizedError):
            _login(svc, db, password="wrong-password")
    # Теперь закрыт даже верный пароль — до истечения блокировки.
    with pytest.raises(TooManyRequestsError) as exc:
        _login(svc, db)
    assert exc.value.retry_after == security.LOGIN_LOCK_SECONDS
    assert "15 мин" in str(exc.value)


def test_successful_login_resets_failures(fake_redis):
    svc = _service(_user(security.get_password_hash(PASSWORD)))
    db = MagicMock()
    for _ in range(security.LOGIN_MAX_FAILURES - 1):
        with pytest.raises(UnauthorizedError):
            _login(svc, db, password="wrong-password")
    _login(svc, db)
    assert fake_redis.kv == {}


def test_failures_counted_for_unknown_email_and_email_not_stored(fake_redis):
    svc = _service(None)
    with patch("app.modules.identity.service.burn_password_check") as burn, pytest.raises(UnauthorizedError):
        _login(svc, MagicMock())
    burn.assert_called_once_with(PASSWORD)  # время ответа как у неверного пароля
    [key] = fake_redis.kv
    assert EMAIL not in key and key.startswith("login_fail:")


def test_email_case_does_not_bypass_lock(fake_redis):
    for _ in range(security.LOGIN_MAX_FAILURES):
        security.register_login_failure("Client@Novex.KZ ")
    assert security.login_lock_seconds_left(EMAIL) == security.LOGIN_LOCK_SECONDS


def test_redis_down_does_not_block_login(monkeypatch):
    broken = MagicMock()
    broken.get.side_effect = ConnectionError("redis down")
    broken.incr.side_effect = ConnectionError("redis down")
    monkeypatch.setattr(_redis_module, "_client", broken)
    assert security.login_lock_seconds_left(EMAIL) == 0
    security.register_login_failure(EMAIL)  # не бросает


def test_lock_returns_429_with_retry_after(client, fake_redis):
    for _ in range(security.LOGIN_MAX_FAILURES):
        security.register_login_failure(EMAIL)
    r = client.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD},
                    headers={"X-Locale": "kk"})
    assert r.status_code == 429
    assert r.headers["Retry-After"] == str(security.LOGIN_LOCK_SECONDS)
    assert "15 минуттан кейін" in r.json()["detail"]
