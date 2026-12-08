"""Мобильное приложение: вход (B1), лимиты по пользователю (B3), удаление
аккаунта (B7), устройства и push (B2), настройки приложения (B4)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session
from starlette.requests import Request

import app.core.redis as _redis_module
from app.core.exceptions import ConflictError, UnauthorizedError
from app.core.limiter import rate_limit_key
from app.core.security import (
    consume_mobile_refresh_token,
    create_mobile_refresh_token,
    invalidate_user_tokens,
    revoke_all_mobile_refresh_tokens,
    revoke_mobile_refresh_token,
)
from app.modules.devices import push
from app.modules.identity.models import RoleCode
from tests.api.conftest import make_profile, make_token, make_token_response

DEVICE = "device-abc-123"
TOKEN = "ExponentPushToken[abcdefghijklmnop]"


class FakeRedis:
    """Минимальный Redis в памяти для refresh-токенов приложения."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}

    def get(self, key):
        return self.kv.get(key)

    def setex(self, key, _ttl, value):
        self.kv[key] = str(value)
        return True

    def incr(self, key):
        self.kv[key] = str(int(self.kv.get(key, "0")) + 1)
        return int(self.kv[key])

    def delete(self, *keys):
        for key in keys:
            self.kv.pop(key, None)
            self.sets.pop(key, None)
        return len(keys)

    def eval(self, _script, _n, key):  # _CONSUME_SCRIPT: GET + DEL
        return self.kv.pop(key, None)

    def sadd(self, key, value):
        self.sets.setdefault(key, set()).add(value)

    def srem(self, key, value):
        self.sets.get(key, set()).discard(value)

    def smembers(self, key):
        return set(self.sets.get(key, set()))

    def expire(self, *_args):
        return True


@pytest.fixture
def fake_redis(monkeypatch):
    r = FakeRedis()
    monkeypatch.setattr(_redis_module, "_client", r)
    return r


# ── Refresh-токены приложения ─────────────────────────────────────────────────


def test_refresh_token_rotates_and_is_single_use(fake_redis):
    token = create_mobile_refresh_token(7, DEVICE)
    assert consume_mobile_refresh_token(token, DEVICE) == 7
    # Повторное использование (украденный старый токен) не проходит.
    assert consume_mobile_refresh_token(token, DEVICE) is None


def test_refresh_token_bound_to_device(fake_redis):
    token = create_mobile_refresh_token(7, DEVICE)
    assert consume_mobile_refresh_token(token, "other-device-1") is None
    # Попытка с чужого устройства гасит токен и для владельца.
    assert consume_mobile_refresh_token(token, DEVICE) is None


def test_refresh_token_dies_after_invalidate(fake_redis):
    token = create_mobile_refresh_token(7, DEVICE)
    invalidate_user_tokens(7)
    assert consume_mobile_refresh_token(token, DEVICE) is None


def test_revoke_single_and_all(fake_redis):
    a = create_mobile_refresh_token(7, DEVICE)
    b = create_mobile_refresh_token(7, "device-two-22")
    assert revoke_mobile_refresh_token(a, "wrong-device") is None
    assert revoke_mobile_refresh_token(a, DEVICE) == 7
    assert consume_mobile_refresh_token(a, DEVICE) is None
    revoke_all_mobile_refresh_tokens(7)
    assert consume_mobile_refresh_token(b, "device-two-22") is None


# ── /mobile/auth/* ────────────────────────────────────────────────────────────


def test_mobile_login_returns_token_pair(client):
    profile = make_profile()
    with (
        patch("app.api.v1.mobile_auth.identity_service.authenticate_user",
              return_value=make_token_response(profile)),
        patch("app.api.v1.mobile_auth.create_mobile_refresh_token", return_value="r" * 40) as create,
    ):
        r = client.post("/api/v1/mobile/auth/login",
                        json={"email": "user@example.com", "password": "securepass1", "device_id": DEVICE})
    assert r.status_code == 200
    body = r.json()
    assert body["refresh_token"] == "r" * 40
    assert body["token_type"] == "bearer"
    assert body["profile"]["email"] == "user@example.com"
    create.assert_called_once_with(1, DEVICE)
    # Приложение не использует cookie сайта.
    assert "access_token" not in r.cookies


def test_mobile_login_wrong_password(client):
    with patch("app.api.v1.mobile_auth.identity_service.authenticate_user",
               side_effect=UnauthorizedError("Неверный email или пароль.")):
        r = client.post("/api/v1/mobile/auth/login",
                        json={"email": "user@example.com", "password": "wrongpass1", "device_id": DEVICE})
    assert r.status_code == 401


def test_mobile_refresh_rejects_unknown_token(client):
    with patch("app.api.v1.mobile_auth.consume_mobile_refresh_token", return_value=None):
        r = client.post("/api/v1/mobile/auth/refresh", json={"refresh_token": "x" * 40, "device_id": DEVICE})
    assert r.status_code == 401


def test_mobile_refresh_rejects_inactive_user(client):
    user = SimpleNamespace(id=1, is_active=False, role=None)
    with (
        patch("app.api.v1.mobile_auth.consume_mobile_refresh_token", return_value=1),
        patch("app.api.v1.mobile_auth.identity_repository.get_user_by_id", return_value=user),
    ):
        r = client.post("/api/v1/mobile/auth/refresh", json={"refresh_token": "x" * 40, "device_id": DEVICE})
    assert r.status_code == 401


def test_mobile_refresh_issues_new_pair(client):
    user = SimpleNamespace(id=1, is_active=True, role=SimpleNamespace(code=RoleCode.CUSTOMER))
    with (
        patch("app.api.v1.mobile_auth.consume_mobile_refresh_token", return_value=1),
        patch("app.api.v1.mobile_auth.identity_repository.get_user_by_id", return_value=user),
        patch("app.api.v1.mobile_auth.create_mobile_refresh_token", return_value="n" * 40),
    ):
        r = client.post("/api/v1/mobile/auth/refresh", json={"refresh_token": "x" * 40, "device_id": DEVICE})
    assert r.status_code == 200
    assert r.json()["refresh_token"] == "n" * 40
    assert r.json()["access_token"]


def test_mobile_logout_forgets_device(client, mock_db):
    with (
        patch("app.api.v1.mobile_auth.revoke_mobile_refresh_token", return_value=1),
        patch("app.api.v1.mobile_auth.devices_repository.delete_for_device") as forget,
    ):
        r = client.post("/api/v1/mobile/auth/logout", json={"refresh_token": "x" * 40, "device_id": DEVICE})
    assert r.status_code == 204
    forget.assert_called_once_with(mock_db, user_id=1, device_id=DEVICE)


def test_mobile_logout_is_idempotent(client):
    with (
        patch("app.api.v1.mobile_auth.revoke_mobile_refresh_token", return_value=None),
        patch("app.api.v1.mobile_auth.devices_repository.delete_for_device") as forget,
    ):
        r = client.post("/api/v1/mobile/auth/logout", json={"refresh_token": "x" * 40, "device_id": DEVICE})
    assert r.status_code == 204
    forget.assert_not_called()


# ── Ключ лимита (B3) ──────────────────────────────────────────────────────────


def _request(headers: dict[str, str]) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "headers": raw, "client": ("10.0.0.9", 1234)})


def test_rate_limit_key_per_user_for_signed_in():
    token = make_token(42, "customer")
    assert rate_limit_key(_request({"Authorization": f"Bearer {token}", "X-Real-IP": "1.2.3.4"})) == "user:42"


def test_rate_limit_key_falls_back_to_ip():
    assert rate_limit_key(_request({"X-Real-IP": "1.2.3.4"})) == "ip:1.2.3.4"
    # Поддельный токен не даёт отдельной «корзины».
    assert rate_limit_key(_request({"Authorization": "Bearer forged", "X-Real-IP": "1.2.3.4"})) == "ip:1.2.3.4"


# ── DELETE /profile (B7) ──────────────────────────────────────────────────────


def _auth(user_id: int = 1) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_token(user_id, 'customer')}"}


def test_delete_account_ok(client, mock_db):
    with patch("app.api.v1.profile.identity_service.delete_account") as delete:
        r = client.request("DELETE", "/api/v1/profile", json={"password": "securepass1"}, headers=_auth())
    assert r.status_code == 204
    delete.assert_called_once_with(mock_db, 1, "securepass1")


def test_delete_account_wrong_password_is_400_not_401(client):
    with patch("app.api.v1.profile.identity_service.delete_account",
               side_effect=UnauthorizedError("Неверный пароль.")):
        r = client.request("DELETE", "/api/v1/profile", json={"password": "bad"}, headers=_auth())
    # 401 приложение приняло бы за истёкшую сессию и разлогинило клиента.
    assert r.status_code == 400


def test_delete_account_blocked_by_active_orders(client):
    with patch("app.api.v1.profile.identity_service.delete_account",
               side_effect=ConflictError("Заказы в работе: 2.")):
        r = client.request("DELETE", "/api/v1/profile", json={"password": "securepass1"}, headers=_auth())
    assert r.status_code == 409
    assert "Заказы в работе" in r.json()["detail"]


def test_delete_account_requires_auth(client):
    r = client.request("DELETE", "/api/v1/profile", json={"password": "securepass1"})
    assert r.status_code == 401


def _service_with_user(user):
    from app.modules.identity.service import IdentityService

    svc = IdentityService()
    svc.repository = MagicMock()
    svc.repository.get_user_by_id.return_value = user
    return svc


def _customer(**kw):
    profile = SimpleNamespace(company_name="ТОО Ромашка", tax_id="990101300123")
    base = dict(
        id=5, email="a@b.kz", password_hash="h", full_name="Имя", phone="+7700", is_active=True,
        deleted_at=None, locale="ru", role=SimpleNamespace(code=RoleCode.CUSTOMER), customer_profile=profile,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _db_with_orders(statuses: list[str]):
    db = MagicMock()
    db.scalars.return_value.all.return_value = [
        SimpleNamespace(id=i + 1, status=s) for i, s in enumerate(statuses)
    ]
    return db


def test_delete_account_service_blocks_orders_in_progress():
    user = _customer()
    svc = _service_with_user(user)
    with patch("app.modules.identity.service.verify_password", return_value=True):
        with pytest.raises(ConflictError):
            svc.delete_account(_db_with_orders(["delivered", "in_transit"]), 5, "pw")
    assert user.is_active is True


def test_delete_account_service_blocks_debt():
    from decimal import Decimal

    svc = _service_with_user(_customer())
    with (
        patch("app.modules.identity.service.verify_password", return_value=True),
        patch("app.modules.contracts.service.ContractsService.debt", return_value=(Decimal("100"), 1)),
        pytest.raises(ConflictError),
    ):
        svc.delete_account(_db_with_orders(["delivered"]), 5, "pw")


def test_delete_account_service_wrong_password():
    svc = _service_with_user(_customer())
    with patch("app.modules.identity.service.verify_password", return_value=False):
        with pytest.raises(UnauthorizedError):
            svc.delete_account(_db_with_orders([]), 5, "bad")


def test_delete_account_service_anonymizes_and_cancels(monkeypatch):
    from decimal import Decimal

    user = _customer()
    svc = _service_with_user(user)
    db = _db_with_orders(["draft", "awaiting_payment", "delivered"])
    with (
        patch("app.modules.identity.service.verify_password", return_value=True),
        patch("app.modules.contracts.service.ContractsService.debt", return_value=(Decimal("0"), 0)),
        patch("app.modules.cancellations.service.CancellationRequestsService.request_cancellation") as cancel,
        patch("app.core.security.invalidate_user_tokens") as invalidate,
        patch("app.core.security.revoke_all_mobile_refresh_tokens") as revoke_all,
    ):
        svc.delete_account(db, 5, "pw")

    orders = db.scalars.return_value.all.return_value
    assert orders[0].status == "cancelled"  # черновик
    cancel.assert_called_once()
    assert cancel.call_args.kwargs["order_id"] == 2
    assert orders[2].status == "delivered"  # доставленные остаются как есть
    assert user.email.endswith("@deleted.novex.invalid")
    assert user.full_name is None and user.phone is None
    assert user.is_active is False and user.deleted_at is not None
    assert user.customer_profile.tax_id is None and user.customer_profile.company_name is None
    db.commit.assert_called()
    invalidate.assert_called_once_with(5)
    revoke_all.assert_called_once_with(5)


def test_delete_account_service_refuses_staff():
    svc = _service_with_user(_customer(role=SimpleNamespace(code=RoleCode.ADMIN)))
    with patch("app.modules.identity.service.verify_password", return_value=True):
        with pytest.raises(ConflictError):
            svc.delete_account(_db_with_orders([]), 5, "pw")


# ── /devices (B2) ─────────────────────────────────────────────────────────────


def test_register_device(client, mock_db):
    device = SimpleNamespace(device_id=DEVICE, platform="ios")
    with patch("app.api.v1.devices._repo.upsert", return_value=device) as upsert:
        r = client.post("/api/v1/devices", headers=_auth(),
                        json={"token": TOKEN, "device_id": DEVICE, "platform": "ios", "app_version": "1.0.0"})
    assert r.status_code == 200
    assert r.json() == {"device_id": DEVICE, "platform": "ios"}
    upsert.assert_called_once_with(mock_db, user_id=1, device_id=DEVICE, token=TOKEN,
                                   platform="ios", app_version="1.0.0")


def test_register_device_rejects_non_expo_token(client):
    r = client.post("/api/v1/devices", headers=_auth(),
                    json={"token": "fcm:" + "a" * 40, "device_id": DEVICE, "platform": "android"})
    assert r.status_code == 422


def test_unregister_device(client, mock_db):
    with patch("app.api.v1.devices._repo.delete_for_device") as delete:
        r = client.delete(f"/api/v1/devices/{DEVICE}", headers=_auth())
    assert r.status_code == 204
    delete.assert_called_once_with(mock_db, user_id=1, device_id=DEVICE)


# ── Push ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("link,expected", [
    ("/dashboard/orders/15", 15),
    ("/kz/dashboard/orders/15?tab=docs", 15),
    ("/checkout?draftId=3", None),
    (None, None),
])
def test_order_id_from_link(link, expected):
    assert push.order_id_from_link(link) == expected


def test_build_messages_carries_order_id():
    msgs = push.build_messages([TOKEN], notification_id=9, type_="order_status", title="Доставлено",
                               body=None, link_url="/dashboard/orders/15")
    assert msgs == [{
        "to": TOKEN, "title": "Доставлено", "sound": "default", "channelId": "default", "priority": "high",
        "data": {"notification_id": 9, "type": "order_status", "order_id": 15, "link_url": "/dashboard/orders/15"},
    }]


def _expo_client(*payloads):
    client = MagicMock()
    responses = []
    for payload in payloads:
        response = MagicMock()
        response.json.return_value = payload
        responses.append(response)
    client.__enter__.return_value.post.side_effect = responses
    return client


def test_send_expo_returns_tickets_and_unregistered_tokens(caplog):
    client = _expo_client({"data": [
        {"status": "ok", "id": "t-1"},
        {"status": "error", "message": "gone", "details": {"error": "DeviceNotRegistered"}},
        {"status": "error", "message": "bad key", "details": {"error": "InvalidCredentials"}},
    ]})
    with patch("app.modules.devices.push.httpx.Client", return_value=client), caplog.at_level("WARNING"):
        sent = push.send_expo([{"to": "A"}, {"to": "B"}, {"to": "C"}], url="https://expo.test", access_token="t")
    assert sent.tickets == [("t-1", "A")]
    assert sent.dead_tokens == ["B"]
    headers = client.__enter__.return_value.post.call_args.kwargs["headers"]
    assert headers["Authorization"] == "Bearer t"
    alerts = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(alerts) == 1 and "InvalidCredentials" in alerts[0].getMessage()


def test_fetch_receipts_in_batches_of_1000():
    ids = [f"t-{i}" for i in range(1500)]
    client = _expo_client({"data": {"t-0": {"status": "ok"}}}, {"data": {"t-1499": {"status": "ok"}}})
    with patch("app.modules.devices.push.httpx.Client", return_value=client):
        receipts = push.fetch_receipts(ids, url="https://expo.test/receipts")
    calls = client.__enter__.return_value.post.call_args_list
    assert [len(c.kwargs["json"]["ids"]) for c in calls] == [1000, 500]
    assert set(receipts) == {"t-0", "t-1499"}


def test_classify_receipts():
    tickets = {"ok": "A", "gone": "B", "creds": "C", "big": "D", "pending": "E"}
    receipts = {
        "ok": {"status": "ok"},
        "gone": {"status": "error", "details": {"error": "DeviceNotRegistered"}},
        "creds": {"status": "error", "message": "FCM key", "details": {"error": "InvalidCredentials"}},
        "big": {"status": "error", "details": {"error": "MessageTooBig"}},
    }
    result = push.classify_receipts(tickets, receipts)
    assert sorted(result.checked) == ["big", "creds", "gone", "ok"]  # pending — ждём
    assert result.dead_tokens == ["B"]
    assert result.errors == {"InvalidCredentials": 1, "MessageTooBig": 1}
    assert result.examples["InvalidCredentials"] == "FCM key"


def test_push_published_only_after_commit():
    session = Session()
    push.queue_push(session, 11)
    with patch("app.core.streams.publish") as publish:
        push._drop_after_rollback(session)
        push._publish_after_commit(session)
        publish.assert_not_called()

        push.queue_push(session, 12)
        push._publish_after_commit(session)
        publish.assert_called_once_with("novex:push", {"notification_id": "12"})


def test_push_publish_failure_does_not_raise():
    session = Session()
    push.queue_push(session, 13)
    with patch("app.core.streams.publish", side_effect=RuntimeError("redis down")):
        push._publish_after_commit(session)  # не бросает


# ── /app/config (B4) ──────────────────────────────────────────────────────────


def test_app_config_uses_settings_and_env_defaults(client):
    stored = {"app.min_version_ios": "1.4.0", "app.support_phone": "+7 700 000 00 00"}
    with patch("app.api.v1.app_config._repo.get", side_effect=lambda _db, key, default="": stored.get(key, default)):
        r = client.get("/api/v1/app/config")
    assert r.status_code == 200
    body = r.json()
    assert body["min_version"]["ios"] == "1.4.0"
    assert body["min_version"]["android"] == "1.0.0"  # из окружения
    assert body["support"]["phone"] == "+7 700 000 00 00"
    assert body["support"]["email"] == "support@novex.kz"
    assert "max-age" in r.headers["Cache-Control"]


# ── Квитанции Expo (workers/jobs/check_push_receipts.py) ──────────────────────


def test_check_push_receipts_job(caplog):
    from datetime import datetime

    from workers.jobs import check_push_receipts as job

    now = datetime(2026, 12, 8, 12, 0)
    db = MagicMock()
    receipts = {
        "t-1": {"status": "ok"},
        "t-2": {"status": "error", "details": {"error": "DeviceNotRegistered"}},
        "t-3": {"status": "error", "message": "APNs", "details": {"error": "InvalidCredentials"}},
    }
    with (
        patch.object(job._tickets, "delete_sent_before", return_value=2) as expire,
        patch.object(job._tickets, "due", return_value={"t-1": "A", "t-2": "B", "t-3": "C", "t-4": "D"}) as due,
        patch.object(job._tickets, "delete") as delete,
        patch.object(job._devices, "delete_tokens") as delete_tokens,
        patch.object(job, "fetch_receipts", return_value=receipts) as fetch,
        caplog.at_level("INFO"),
    ):
        job._run(db, now)

    expire.assert_called_once_with(db, now - job.RECEIPT_TTL)
    due.assert_called_once_with(db, sent_before=now - job.RECEIPT_DELAY, limit=job._MAX_PER_RUN)
    assert fetch.call_args.args[0] == ["t-1", "t-2", "t-3", "t-4"]
    delete_tokens.assert_called_once_with(db, ["B"])
    delete.assert_called_once_with(db, ["t-1", "t-2", "t-3"])  # t-4 без квитанции — остаётся
    assert db.commit.call_count == 2
    assert any(r.levelname == "ERROR" and "InvalidCredentials" in r.getMessage() for r in caplog.records)


def test_check_push_receipts_keeps_tickets_when_expo_is_down():
    from datetime import datetime

    from workers.jobs import check_push_receipts as job

    db = MagicMock()
    with (
        patch.object(job._tickets, "delete_sent_before", return_value=0),
        patch.object(job._tickets, "due", return_value={"t-1": "A"}),
        patch.object(job._tickets, "delete") as delete,
        patch.object(job, "fetch_receipts", side_effect=RuntimeError("expo down")),
        pytest.raises(RuntimeError),
    ):
        job._run(db, datetime(2026, 12, 8, 12, 0))
    delete.assert_not_called()


def test_push_consumer_saves_tickets_and_drops_dead_tokens():
    from workers.consumers import push_consumer

    notification = SimpleNamespace(id=5, user_id=1, type="order_status", title="Доставлено",
                                   body=None, link_url=None)
    db = MagicMock()
    db.get.return_value = notification
    session = MagicMock()
    session.__enter__.return_value = db
    sent = push.SendResult(tickets=[("t-1", "A")], dead_tokens=["B"])
    with (
        patch("app.core.db.SessionLocal", return_value=session),
        patch("app.modules.devices.repository.DevicesRepository.tokens_for_user", return_value=["A", "B"]),
        patch("app.modules.devices.repository.DevicesRepository.delete_tokens") as delete_tokens,
        patch("app.modules.devices.repository.PushTicketsRepository.add") as add,
        patch("app.modules.devices.push.send_expo", return_value=sent),
    ):
        push_consumer.process({"notification_id": "5"})
    assert add.call_args.args[1] == [("t-1", "A")]
    delete_tokens.assert_called_once_with(db, ["B"])
    db.commit.assert_called_once()


# ── /admin/settings: раздел «Мобильное приложение» ───────────────────────────


def _as_admin():
    from app.core.dependencies import get_current_user
    from app.main import app
    from tests.api.conftest import make_mock_user

    app.dependency_overrides[get_current_user] = lambda: make_mock_user(2, RoleCode.ADMIN)


def test_admin_settings_returns_stored_and_default_app_values(client):
    _as_admin()
    stored = {"app.min_version_ios": "1.4.0"}
    with patch("app.api.v1.admin_settings._repo.get",
               side_effect=lambda _db, key, default="": stored.get(key, default)):
        r = client.get("/api/v1/admin/settings")
    assert r.status_code == 200
    body = r.json()
    assert body["mobile_app"]["min_version_ios"] == "1.4.0"
    assert body["mobile_app"]["min_version_android"] == ""  # не задано — пусто, а не значение окружения
    assert body["mobile_app_defaults"]["min_version_android"] == "1.0.0"
    assert body["mobile_app_defaults"]["support_email"] == "support@novex.kz"


_VALID_APP = {
    "min_version_ios": "1.2.3", "min_version_android": "", "store_url_ios": "https://apps.apple.com/app/id1",
    "store_url_android": "", "support_phone": "+7 (700) 000-00-00", "support_email": "help@novex.kz",
    "support_whatsapp": "+7 700 000 00 00",
}


def test_admin_settings_saves_app_values(client):
    _as_admin()
    with (
        patch("app.api.v1.admin_settings._repo.set") as set_value,
        patch("app.api.v1.admin_settings._repo.get", side_effect=lambda _db, key, default="": default),
        patch("app.api.v1.admin_settings._audit_svc.log"),
    ):
        payload = {"mobile_app": {**_VALID_APP, "support_email": " help@novex.kz "}}
        r = client.patch("/api/v1/admin/settings", json=payload)
    assert r.status_code == 200
    saved = {c.args[1]: c.args[2] for c in set_value.call_args_list}
    assert saved["app.min_version_ios"] == "1.2.3"
    assert saved["app.support_email"] == "help@novex.kz"
    assert saved["app.store_url_android"] == ""


@pytest.mark.parametrize("field,value", [
    ("min_version_ios", "1.2"),
    ("min_version_android", "v1.2.3"),
    ("store_url_ios", "http://apps.apple.com/app"),
    ("store_url_android", "play.google.com"),
    ("support_phone", "12345"),
    ("support_email", "help@novex"),
    ("support_whatsapp", "+7 700 abc"),
])
def test_admin_settings_rejects_bad_app_values(client, field, value):
    _as_admin()
    with patch("app.api.v1.admin_settings._repo.set") as set_value:
        r = client.patch("/api/v1/admin/settings",
                         json={"commission_rate": "0.05", "mobile_app": {**_VALID_APP, field: value}})
    assert r.status_code == 422
    set_value.assert_not_called()  # ни комиссия, ни остальное не сохранены
