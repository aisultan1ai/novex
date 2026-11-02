"""Errors that reach customers (audit 2026-10-08).

* unverified email is a machine-readable 403 the frontend turns into a
  «подтвердите email» panel (not a raw "Request failed with status 403");
* unexpected errors become a Russian JSON message, not a bare 500 page;
* public lookups never leak internal exception text;
* customer-facing modules contain no new English user messages.
"""
from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

import app.api.v1.cse as cse_api
from app.core.dependencies import get_current_user
from app.main import app
from app.modules.identity.models import RoleCode
from tests.api.conftest import make_mock_user


def test_unverified_email_gets_machine_readable_403(client, customer_token):
    user = make_mock_user(1, RoleCode.CUSTOMER)
    user.email_verified_at = None
    app.dependency_overrides[get_current_user] = lambda: user

    r = client.post(
        "/api/v1/orders/drafts/1/checkout",
        headers={"Authorization": f"Bearer {customer_token}"},
    )

    assert r.status_code == 403
    detail = r.json()["detail"]
    assert detail["code"] == "email_not_verified"  # the frontend keys off this
    assert re.search("[А-Яа-я]", detail["message"])


async def test_unexpected_error_returns_russian_json():
    # Starlette's ServerErrorMiddleware bypasses the Exception handler and
    # returns a debug traceback when app.debug is True (local .env sets it).
    # Flip to prod mode and drive the ASGI app directly to exercise the real
    # error path a customer would hit under uvicorn.
    async def boom() -> None:
        raise RuntimeError("secret internal detail")

    app.add_api_route("/api/v1/__boom", boom, methods=["GET"])
    prev_debug = app.debug
    app.debug = False
    app.middleware_stack = None
    try:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.get("/api/v1/__boom")
    finally:
        app.router.routes.pop()
        app.debug = prev_debug
        app.middleware_stack = None

    assert r.status_code == 500
    assert r.headers["content-type"].startswith("application/json")
    body = r.json()["detail"]
    assert re.search("[А-Яа-я]", body)
    assert "secret" not in body and "RuntimeError" not in body


def test_public_cse_lookup_does_not_leak_internal_error(client, monkeypatch):
    failing = MagicMock()
    failing.search_geography.side_effect = RuntimeError("http://carrier-gateway:8100/secret-path 500")
    monkeypatch.setattr(cse_api, "_client", failing)
    monkeypatch.setattr(cse_api, "_get_cse_creds", lambda db: {"login": "x"})

    r = client.get("/api/v1/carriers/cse/geography?search=Алматы")

    assert r.status_code == 502
    assert "secret-path" not in r.text and "carrier-gateway" not in r.text
    assert re.search("[А-Яа-я]", r.json()["detail"])


# Customer-facing modules must raise Russian messages. Add a Russian text, not
# an English one, when you add a new error here.
_CUSTOMER_FACING = [
    "app/modules/orders/service.py",
    "app/modules/identity/service.py",
    "app/modules/payments/payment_service.py",
    "app/modules/quotes/service.py",
    "app/core/dependencies.py",
    "app/core/security.py",
    "app/core/storage.py",
    "app/api/v1/shipping.py",
]
_MESSAGE = re.compile(
    r"""(?:detail\s*=\s*|raise\s+\w+(?:Error|Exception)\(\s*|HTTPException\(\s*\d+\s*,\s*)f?(["'])((?:(?!\1).)*)\1"""
)
# Developer-only strings (startup / infrastructure failures that never reach a customer).
_ALLOWED = {
    "MinIO is unavailable — file cannot be persisted",
    "MinIO unavailable — cannot generate presigned path",
    "CSE creds inactive",  # internal; caught in cse_recalc and downgraded to "no recalculation"
}


@pytest.mark.parametrize("path", _CUSTOMER_FACING)
def test_no_english_user_messages(path):
    root = Path(__file__).resolve().parents[2]
    offenders = []
    for lineno, line in enumerate((root / path).read_text(encoding="utf-8").splitlines(), 1):
        for m in _MESSAGE.finditer(line):
            msg = m.group(2)
            if msg in _ALLOWED or re.search("[А-Яа-яЁё]", msg):
                continue
            if re.search("[A-Za-z]{3,}", msg):
                offenders.append(f"{path}:{lineno}: {msg}")
    assert not offenders, "English user-facing messages:\n" + "\n".join(offenders)
