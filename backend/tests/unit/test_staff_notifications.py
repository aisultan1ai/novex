"""Staff email alerts (audit 2026-10-04, T7). Redis/SMTP are mocked."""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import app.modules.notifications.staff as staff
from app.core.email_templates import staff_email


def test_notify_staff_queues_one_email_per_recipient(monkeypatch):
    published = []
    monkeypatch.setattr(staff, "publish", lambda stream, data: published.append(data))
    db = MagicMock()
    db.scalars.return_value.all.return_value = ["admin@novex.kz", None, "op@novex.kz"]

    staff.notify_staff(db, event="payment_proof", order_id=42)

    assert [p["to_email_override"] for p in published] == ["admin@novex.kz", "op@novex.kz"]
    assert all(p["event_type"] == "staff_payment_proof" and p["order_id"] == "42" for p in published)


def test_notify_staff_never_raises(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("redis down")
    monkeypatch.setattr(staff, "publish", boom)
    db = MagicMock()
    db.scalars.return_value.all.return_value = ["admin@novex.kz"]

    staff.notify_staff(db, event="dispatch_failed", order_id=1, payload={"error": "x"})


def test_notify_staff_ignores_unknown_event(monkeypatch):
    published = []
    monkeypatch.setattr(staff, "publish", lambda s, d: published.append(d))
    staff.notify_staff(MagicMock(), event="something_else", order_id=1)
    assert published == []


def test_staff_templates_render_and_escape():
    for event in ("staff_payment_proof", "staff_cancellation_request", "staff_dispatch_failed"):
        subject, html = staff_email(event, 42, {"reason": "<b>x</b>", "error": "<script>"})
        assert "#42" in subject
        assert "/dashboard/admin/orders?order=42" in html
        assert "<script>" not in html and "<b>x</b>" not in html
    assert staff_email("staff_unknown", 1, {}) is None


def test_email_consumer_routes_staff_event(monkeypatch):
    import app.core.email as email_module
    from workers.consumers import email_consumer

    sent = []
    monkeypatch.setattr(email_module, "send_email", lambda to, subject, html: sent.append((to, subject)))
    email_consumer._process({
        "user_id": "0", "order_id": "42", "event_type": "staff_payment_proof",
        "payload": json.dumps({}), "to_email_override": "op@novex.kz",
    })
    assert sent == [("op@novex.kz", "Проверьте оплату по заказу #42")]
