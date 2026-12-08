"""Безопасность загрузок и webhook оплаты.

* Файл принимается, только если по содержимому это JPG, PNG или PDF; хранится
  с настоящим типом, а не с тем, что прислал клиент.
* Webhook Kaspi подтверждает оплату — без секрета и верной подписи он закрыт.
"""

from __future__ import annotations

import hashlib
import hmac
from unittest.mock import MagicMock, patch

import pytest

from app.core.config import get_settings
from app.core.storage import MinioStorageService, validate_upload

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100
PDF = b"%PDF-1.7\n" + b"0" * 100


@pytest.mark.parametrize("data,name,declared,expected", [
    (JPEG, "receipt.jpg", "image/jpeg", "image/jpeg"),
    (PNG, "receipt.png", "image/png", "image/png"),
    (PDF, "receipt.pdf", "application/pdf", "application/pdf"),
    # Клиент ошибся с типом — сохраняем как есть на самом деле.
    (PNG, "receipt.jpg", "image/jpeg", "image/png"),
])
def test_upload_accepts_real_images_and_pdf(data, name, declared, expected):
    assert validate_upload(data, name, declared) == expected


@pytest.mark.parametrize("data", [
    b"<html><script>alert(1)</script></html>",
    b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>',
    b"PK\x03\x04 zip archive",
    b"#!/bin/sh\nrm -rf /",
    b"",
])
def test_upload_rejects_unknown_content_named_as_pdf(data):
    with pytest.raises(ValueError):
        validate_upload(data, "receipt.pdf", "application/pdf")


@pytest.mark.parametrize("name,declared", [
    ("receipt.html", "application/pdf"),
    ("receipt.pdf", "text/html"),
    ("receipt.svg", "image/svg+xml"),
])
def test_upload_rejects_bad_name_or_declared_type(name, declared):
    with pytest.raises(ValueError):
        validate_upload(PDF, name, declared)


def test_upload_rejects_oversized_file():
    with pytest.raises(ValueError):
        validate_upload(PDF + b"0" * (5 * 1024 * 1024), "receipt.pdf", "application/pdf")


def test_stored_object_uses_real_type_and_extension():
    storage = MinioStorageService.__new__(MinioStorageService)
    storage._client = MagicMock()
    storage._bucket = "novex"
    storage._presign_client = None
    uploaded = storage.upload_file(
        file_data=PNG, original_name="receipt.jpg", mime_type="image/jpeg", folder="payment_proofs/1",
    )
    _, kwargs = storage._client.put_object.call_args
    assert kwargs["content_type"] == "image/png"
    assert uploaded.object_name.startswith("payment_proofs/1/") and uploaded.object_name.endswith(".png")
    assert uploaded.file_mime_type == "image/png"


# ── Kaspi webhook ─────────────────────────────────────────────────────────────

_BODY = b'{"orderId": "1", "status": "paid", "amount": 1000, "eventId": "e-1"}'


@pytest.fixture
def kaspi_settings(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "kaspi_merchant_id", "merchant")
    return settings


def test_kaspi_webhook_closed_without_secret(client, mock_db, kaspi_settings, monkeypatch):
    monkeypatch.setattr(kaspi_settings, "kaspi_webhook_secret", "")
    with patch("app.api.v1.payments._build_kaspi_provider") as provider:
        r = client.post("/api/v1/payments/kaspi/webhook", content=_BODY)
    assert r.status_code == 403
    provider.assert_not_called()
    mock_db.execute.assert_not_called()


def test_kaspi_webhook_rejects_bad_signature(client, mock_db, kaspi_settings, monkeypatch):
    monkeypatch.setattr(kaspi_settings, "kaspi_webhook_secret", "s3cret")
    r = client.post("/api/v1/payments/kaspi/webhook", content=_BODY,
                    headers={"X-Kaspi-Signature": "deadbeef"})
    assert r.status_code == 400
    mock_db.execute.assert_not_called()


def test_kaspi_webhook_accepts_valid_signature(client, mock_db, kaspi_settings, monkeypatch):
    monkeypatch.setattr(kaspi_settings, "kaspi_webhook_secret", "s3cret")
    signature = hmac.new(b"s3cret", _BODY, hashlib.sha256).hexdigest()
    with patch("app.modules.payments.providers.kaspi.KaspiProvider.parse_webhook") as parse:
        parse.return_value = MagicMock(order_id=None, status=None)
        r = client.post("/api/v1/payments/kaspi/webhook", content=_BODY,
                        headers={"X-Kaspi-Signature": signature})
    assert r.status_code == 200
    parse.assert_called_once()
