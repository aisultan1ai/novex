"""Access control for /carriers/cse/* (audit 2026-10-04, T1).

Waybill endpoints expose recipient PII and DELETE cancels a real waybill at
CSE, so they must be staff-only. Reference lookups stay public (the shipment
form calls them) but are rate-limited. The CSE client is mocked throughout —
no request ever reaches CSE.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import app.api.v1.cse as cse_api
from app.core.dependencies import get_current_user
from app.main import app
from app.modules.identity.models import RoleCode
from tests.api.conftest import make_mock_user

_WAYBILL = "12345"

_STAFF_ONLY = [
    ("get", f"/api/v1/carriers/cse/waybills/{_WAYBILL}"),
    ("get", f"/api/v1/carriers/cse/waybills/{_WAYBILL}/tracking"),
    ("get", f"/api/v1/carriers/cse/waybills/{_WAYBILL}/pdf"),
    ("delete", f"/api/v1/carriers/cse/waybills/{_WAYBILL}?reason=x&contact=y&phone=z"),
]


@pytest.fixture
def cse_client(monkeypatch):
    client = MagicMock()
    client.get_documents.return_value = {"number": _WAYBILL, "status": "new"}
    client.tracking.return_value = []
    client.get_print_form.return_value = b"%PDF-1.4"
    client.delete_document.return_value = True
    client.get_available_take_dates.return_value = []
    monkeypatch.setattr(cse_api, "_client", client)
    monkeypatch.setattr(cse_api, "_get_cse_creds", lambda db: {"login": "x"})
    return client


@pytest.mark.parametrize("method,url", _STAFF_ONLY)
def test_waybill_endpoints_reject_anonymous(client, cse_client, method, url):
    r = getattr(client, method)(url)
    assert r.status_code == 401
    cse_client.delete_document.assert_not_called()
    cse_client.get_print_form.assert_not_called()


@pytest.mark.parametrize("method,url", _STAFF_ONLY)
def test_waybill_endpoints_reject_customer(client, cse_client, method, url):
    app.dependency_overrides[get_current_user] = lambda: make_mock_user(1, RoleCode.CUSTOMER)
    r = getattr(client, method)(url)
    assert r.status_code == 403
    cse_client.delete_document.assert_not_called()


@pytest.mark.parametrize("method,url", _STAFF_ONLY)
def test_waybill_endpoints_reject_carrier(client, cse_client, method, url):
    app.dependency_overrides[get_current_user] = lambda: make_mock_user(3, RoleCode.CARRIER)
    r = getattr(client, method)(url)
    assert r.status_code == 403


@pytest.mark.parametrize("role", [RoleCode.ADMIN, RoleCode.OPERATOR])
@pytest.mark.parametrize("method,url", _STAFF_ONLY)
def test_waybill_endpoints_allow_staff(client, cse_client, method, url, role):
    app.dependency_overrides[get_current_user] = lambda: make_mock_user(2, role)
    r = getattr(client, method)(url)
    assert r.status_code == 200


def test_take_dates_stays_public(client, cse_client):
    r = client.get("/api/v1/carriers/cse/take-dates?from_geo=Алматы")
    assert r.status_code == 200
    cse_client.get_available_take_dates.assert_called_once()
