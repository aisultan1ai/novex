"""Operator = read-only on admin reference sections (audit 2026-10-04, T4).

Reads open to operator; every write, plus secret-bearing sections (carrier API
keys, integration / webhook secrets, commission configs, audit), stay admin-only.
Only the auth layer is exercised: a 403 means the guard rejected the request;
anything else means the guard let it through (the mocked DB may then 404/500).
"""
from __future__ import annotations

import pytest

from app.core.dependencies import get_current_user
from app.main import app
from app.modules.identity.models import RoleCode
from tests.api.conftest import make_mock_user

OPERATOR_CAN_READ = [
    "/api/v1/admin/users",
    "/api/v1/admin/users/stats",
    "/api/v1/admin/users/5",
    "/api/v1/admin/carriers",
    "/api/v1/admin/carriers/1",
    "/api/v1/admin/carriers/1/services",
    "/api/v1/admin/carriers/1/services/1/rates",
    "/api/v1/admin/carriers/1/cities",
    "/api/v1/admin/carriers/1/accounts",
    "/api/v1/admin/commissions",
    "/api/v1/admin/commissions/summary",
    "/api/v1/admin/settings",
]

ADMIN_ONLY = [
    ("post", "/api/v1/admin/users", {"email": "a@b.kz", "password": "x" * 12, "role": "customer"}),
    ("patch", "/api/v1/admin/users/5", {"is_active": False}),
    ("post", "/api/v1/admin/carriers", {"code": "x", "name": "X"}),
    ("patch", "/api/v1/admin/carriers/1", {"name": "Y"}),
    ("post", "/api/v1/admin/carriers/1/services", {"name": "S"}),
    ("delete", "/api/v1/admin/carriers/1/services/1/rates/1", None),
    ("post", "/api/v1/admin/carriers/1/cities", {"city": "Алматы", "zone": 1}),
    ("post", "/api/v1/admin/carriers/1/account", {"email": "c@b.kz", "password": "x" * 12}),
    ("get", "/api/v1/admin/carriers/1/integration", None),
    ("get", "/api/v1/admin/carriers/1/integration/logs", None),
    ("patch", "/api/v1/admin/settings", {"commission_rate": "0.1"}),
    ("get", "/api/v1/admin/carrier-api", None),
    ("get", "/api/v1/admin/carrier-webhooks", None),
    ("get", "/api/v1/admin/commission-configs", None),
    ("get", "/api/v1/admin/audit-logs", None),
]


def _as(role: RoleCode) -> None:
    app.dependency_overrides[get_current_user] = lambda: make_mock_user(2, role)


@pytest.mark.parametrize("url", OPERATOR_CAN_READ)
def test_operator_can_read(client, url):
    _as(RoleCode.OPERATOR)
    try:
        r = client.get(url)
    except Exception:
        return  # guard passed; the handler then tripped over the mocked DB
    assert r.status_code != 403, f"{url} rejected operator"


@pytest.mark.parametrize("url", OPERATOR_CAN_READ)
def test_customer_still_blocked(client, url):
    _as(RoleCode.CUSTOMER)
    assert client.get(url).status_code == 403


@pytest.mark.parametrize("method,url,body", ADMIN_ONLY)
def test_operator_cannot_write_or_see_secrets(client, method, url, body):
    _as(RoleCode.OPERATOR)
    kwargs = {"json": body} if body is not None else {}
    r = client.request(method.upper(), url, **kwargs)
    assert r.status_code == 403, f"{method.upper()} {url} allowed operator ({r.status_code})"


def test_work_counters_open_to_operator(client, mock_db):
    _as(RoleCode.OPERATOR)
    mock_db.scalar.return_value = 3
    r = client.get("/api/v1/admin/orders/counters")
    assert r.status_code == 200
    assert set(r.json()) == {
        "payment_review", "awaiting_dispatch", "dispatch_failed",
        "cancellation_pending", "orphan_waybills", "stuck_dispatch_jobs",
        "tariff_requests_pending",
    }


def test_work_counters_closed_to_customer(client):
    _as(RoleCode.CUSTOMER)
    assert client.get("/api/v1/admin/orders/counters").status_code == 403


def test_bank_settings_expose_bik_and_kbe(client, mock_db, monkeypatch):
    """Operators read bank details (incl. the new optional БИК / КБе); defaults are empty."""
    import app.api.v1.admin_settings as settings_api

    values = {"bank_bik": "CASPKZKA", "bank_kbe": "17"}
    monkeypatch.setattr(
        settings_api._repo, "get", lambda db, key, default="": values.get(key, default),
    )
    _as(RoleCode.OPERATOR)

    r = client.get("/api/v1/admin/settings")

    assert r.status_code == 200
    bank = r.json()["bank_transfer"]
    assert bank["bik"] == "CASPKZKA" and bank["kbe"] == "17"
    assert bank["knp"] == "710"  # default kept
