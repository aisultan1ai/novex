"""Клиентский openapi.json для мобильного приложения не раскрывает служебный API."""
from __future__ import annotations

from app.main import app
from scripts.export_openapi import _client_spec, staff_only_operations


def _spec():
    return _client_spec(app.openapi())


def test_no_staff_endpoints_in_client_spec():
    assert staff_only_operations(app, _spec()) == []


def test_client_spec_shape():
    spec = _spec()
    paths = spec["paths"]
    assert not [p for p in paths if p.startswith(("/api/v1/admin", "/api/v1/carrier/", "/api/v1/partners"))]
    assert "/api/v1/auth/login" in paths and "/api/v1/orders" in paths
    assert "post" not in paths["/api/v1/orders/{draft_id}/tracking"]  # админское добавление события
    ops = [op for item in paths.values() for op in item.values()]
    assert all(not any(p["in"] == "cookie" for p in op["parameters"]) for op in ops)
    assert all(any(p["name"] == "X-Locale" for p in op["parameters"]) for op in ops)


def test_guard_detects_staff_endpoint():
    """Если служебный путь не исключён — проверка его находит."""
    full = app.openapi()
    leaks = staff_only_operations(app, full)
    assert "GET /api/v1/carriers/cse/waybills/{waybill_number}" in leaks
    assert any(x.startswith(("GET /api/v1/admin", "POST /api/v1/admin")) for x in leaks)
