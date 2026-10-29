"""Повтор отправки CSE без второй накладной.

Перед созданием накладной dispatch ищет уже созданную по нашему номеру
(NOVEX-000030): прошлая попытка могла дойти до CSE, а ответ — потеряться.
PDF скачивается отдельным шагом после сохранения номера. Шлюз подменён.
"""
# ruff: noqa: F811 — фикстуры db / gateway импортированы и приходят параметрами

from __future__ import annotations

from unittest.mock import patch

import pytest

from app.modules.dispatch.service import DispatchWorker
from tests.integration.conftest import skip_no_db
from tests.integration.test_batch_group_pickup import (  # noqa: F401 — фикстуры
    _bank_details,
    _cse,
    _cse_batch,
    _offline,
    _side_session_on_test_connection,
    db,
    gateway,
)

pytestmark = skip_no_db

EXISTING = "666-0017870-00054527"


def _order(db, carrier="cse"):
    _cse(db, enabled=False)
    _, _, orders = _cse_batch(db, n=1)
    order = orders[0]
    order.carrier_code_snapshot = carrier
    db.flush()
    return order


def test_existing_waybill_is_reused_instead_of_second_one(db, gateway):
    order = _order(db)
    gateway.find_invoice.return_value = EXISTING

    outcome = DispatchWorker()._dispatch_to_carrier(db, order)

    gateway.find_invoice.assert_called_once()
    assert gateway.find_invoice.call_args.args[1] == f"NOVEX-{order.id:06d}"
    gateway.create_invoice.assert_not_called()
    assert (outcome.tracking_number, outcome.fetch_pdf) == (EXISTING, True)


def test_no_existing_waybill_creates_one_without_pdf(db, gateway):
    order = _order(db)

    outcome = DispatchWorker()._dispatch_to_carrier(db, order)

    gateway.create_invoice.assert_called_once()
    assert gateway.create_invoice.call_args.args[1]["with_pdf"] is False
    assert outcome.tracking_number == f"666-0017870-{order.id:08d}" and outcome.fetch_pdf is True


def test_lookup_failure_does_not_create_blindly(db, gateway):
    order = _order(db)
    gateway.find_invoice.side_effect = RuntimeError("CSE Tracking HTTP 502")

    with pytest.raises(RuntimeError, match="отправка будет повторена"):
        DispatchWorker()._dispatch_to_carrier(db, order)
    gateway.create_invoice.assert_not_called()


def test_orphaned_old_waybill_is_not_reused(db, gateway):
    order = _order(db)
    order.orphan_waybill_number = f"666-0017870-00000001, {EXISTING}"
    gateway.find_invoice.return_value = EXISTING

    DispatchWorker()._dispatch_to_carrier(db, order)
    gateway.create_invoice.assert_called_once()


def test_other_carriers_unchanged(db, gateway):
    order = _order(db, carrier="exline")

    outcome = DispatchWorker()._dispatch_to_carrier(db, order)

    gateway.find_invoice.assert_not_called()
    assert "with_pdf" not in gateway.create_invoice.call_args.args[1]
    assert outcome.fetch_pdf is False


def test_pdf_is_fetched_after_number_is_saved(db, gateway):
    order = _order(db)
    gateway.get_invoice_pdf.return_value = b"%PDF-1.4"
    with patch("app.modules.dispatch.service._save_waybill_document") as save:
        DispatchWorker()._fetch_waybill_pdf(db, order, EXISTING)
    save.assert_called_once_with(db, order, EXISTING, b"%PDF-1.4")


def test_pdf_failure_is_not_fatal(db, gateway):
    order = _order(db)
    gateway.get_invoice_pdf.side_effect = RuntimeError("CSE print form error: code=06020")
    with patch("app.modules.dispatch.service._save_waybill_document") as save:
        DispatchWorker()._fetch_waybill_pdf(db, order, EXISTING)  # не бросает
    save.assert_not_called()
