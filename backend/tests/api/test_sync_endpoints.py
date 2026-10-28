"""Вебхуки и загрузки файлов: синхронная работа (БД, MinIO) идёт в пуле потоков.

Раньше эти обработчики были ``async def`` ради ``await request.body()`` /
``await file.read()`` и выполняли синхронные запросы к БД и загрузку в MinIO
прямо в event loop. Теперь тело читает асинхронная зависимость, а обработчик —
обычный ``def``. Тесты проверяют, что поведение прежнее и что обработчик
работает вне event loop.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.core.dependencies import get_current_user, get_current_user_id, require_admin, require_verified_email
from app.main import app


def _assert_not_on_event_loop() -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise AssertionError("handler runs on the event loop")


# ── Вебхук трекинга перевозчика ───────────────────────────────────────────────

_SECRET = "s3cret-webhook"
_URL = "/api/v1/carriers/acme/tracking-webhook"


def _signed(body: dict, *, secret: str = _SECRET, ts: int | None = None) -> tuple[bytes, dict]:
    raw = json.dumps(body).encode()
    sig = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return raw, {
        "X-Novex-Timestamp": str(ts if ts is not None else int(time.time())),
        "X-Carrier-Signature": sig,
        "Content-Type": "application/json",
    }


def _webhook_patches():
    cfg = SimpleNamespace(webhook_secret=_SECRET)
    return (
        patch("app.api.v1.carrier_tracking._webhook_repo.get_by_carrier_code", return_value=cfg),
        patch(
            "app.api.v1.carrier_tracking._integration_log.create",
            side_effect=lambda *a, **k: _assert_not_on_event_loop(),
        ),
    )


def test_webhook_valid_signature_processed_off_event_loop(client, mock_db):
    raw, headers = _signed({"event_id": "e1", "status": "in_transit"})
    p1, p2 = _webhook_patches()
    with p1, p2 as log:
        r = client.post(_URL, content=raw, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True}
    log.assert_called_once()
    mock_db.commit.assert_called_once()


def test_webhook_invalid_signature_rejected(client, mock_db):
    raw, headers = _signed({"event_id": "e2"}, secret="wrong")
    p1, p2 = _webhook_patches()
    with p1, p2:
        r = client.post(_URL, content=raw, headers=headers)
    assert r.status_code == 400
    mock_db.commit.assert_not_called()


def test_webhook_missing_timestamp_rejected(client):
    raw, headers = _signed({"event_id": "e3"})
    del headers["X-Novex-Timestamp"]
    p1, p2 = _webhook_patches()
    with p1, p2:
        r = client.post(_URL, content=raw, headers=headers)
    assert r.status_code == 400


def test_webhook_duplicate_event_skipped(client, mock_db):
    mock_db.scalar.return_value = object()  # событие уже обработано
    raw, headers = _signed({"event_id": "e4"})
    p1, p2 = _webhook_patches()
    with p1, p2 as log:
        r = client.post(_URL, content=raw, headers=headers)
    assert r.json() == {"ok": True, "duplicate": True}
    log.assert_not_called()


# ── Загрузка чека оплаты ──────────────────────────────────────────────────────


def test_upload_proof_reads_file_and_runs_off_event_loop(client):
    payload = b"%PDF-1.4 fake receipt"
    stored: dict = {}

    def _upload_file(*, file_data, original_name, mime_type, folder):
        _assert_not_on_event_loop()
        stored.update(data=file_data, name=original_name, folder=folder)
        return SimpleNamespace(
            object_name="payment_proofs/7/x.pdf", file_name=original_name,
            file_mime_type=mime_type, file_size=len(file_data),
        )

    storage = MagicMock()
    storage.upload_file.side_effect = _upload_file
    user = SimpleNamespace(id=1, is_active=True)
    app.dependency_overrides[get_current_user_id] = lambda: 1
    app.dependency_overrides[require_verified_email] = lambda: user
    with (
        patch("app.api.v1.payments.order_repo.get_order_draft_by_id", return_value=SimpleNamespace(user_id=1)),
        patch("app.api.v1.payments.payment_svc.assert_payment_accepts_proof"),
        patch(
            "app.api.v1.payments.payment_svc.submit_proof",
            return_value=SimpleNamespace(id=5, review_status="pending"),
        ),
        patch("app.api.v1.payments.get_storage", return_value=storage),
        patch("app.modules.notifications.staff.notify_staff"),
    ):
        r = client.post(
            "/api/v1/payments/orders/7/upload-proof",
            data={"payment_id": "3"},
            files={"file": ("receipt.pdf", payload, "application/pdf")},
            headers={"X-Real-IP": "203.0.113.3"},
        )
    assert r.status_code == 201, r.text
    assert r.json()["proof_id"] == 5
    assert stored == {"data": payload, "name": "receipt.pdf", "folder": "payment_proofs/7"}


# ── Загрузка тарифной сетки (админ) ───────────────────────────────────────────


def test_tariff_grid_upload_parses_file(client, mock_db):
    rows = [{
        "zone": 1, "weight_from_kg": 0, "weight_to_kg": 5, "base_price": 1500,
        "currency": "KZT", "eta_days_min": 1, "eta_days_max": 3,
    }]
    mock_db.get.return_value = SimpleNamespace(carrier_id=4)
    admin = SimpleNamespace(id=2, is_active=True)
    app.dependency_overrides[get_current_user] = lambda: admin
    app.dependency_overrides[require_admin] = lambda: admin
    with patch("app.api.v1.admin_carriers.invalidate_tariff_grids") as inv:
        r = client.post(
            "/api/v1/admin/carriers/4/services/9/rates/upload",
            files={"file": ("grid.json", json.dumps(rows).encode(), "application/json")},
        )
    assert r.status_code == 200, r.text
    assert r.json() == {"inserted": 1, "service_id": 9}
    mock_db.commit.assert_called_once()
    inv.assert_called_once()  # кэш сеток сброшен после записи
