"""DocumentType Order/Waybill в Tracking / GetFormsForDocuments / DeleteDocuments.

SaveWaybillOffice возвращает номер Накладной ("666-0017870-00054505"), заказ
на забор (SaveDocuments) — номер Заказа ("666-0000071340"). С неверным типом
CSE отвечает 04020 «документ не найден» (проверено на lk-test.cse.ru) —
клиент выбирает тип по виду номера и при 04020 пробует второй.
Ответы ниже повторяют форму реальных ответов тестового контура.
"""
from __future__ import annotations

import base64
import re
from unittest.mock import MagicMock, patch

import pytest

from app.modules.carriers.api_clients.cse import CSEAPIClient, _doc_types_for

WAYBILL = "666-0017870-00054505"
ORDER = "666-0000071340"
CREDS = {"api_url": "http://cse.invalid", "login": "u", "password": "p"}


def _envelope(method: str, body: str) -> str:
    return (
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
        f'<soap:Body><m:{method}Response xmlns:m="http://www.cargo3.ru"><m:return>'
        f"<m:Key>{method}</m:Key>{body}"
        f"</m:return></m:{method}Response></soap:Body></soap:Envelope>"
    )


def _error_props(code: str) -> str:
    return (
        "<m:Properties><m:Key>Error</m:Key><m:Value>true</m:Value><m:ValueType>boolean</m:ValueType>"
        f"<m:List><m:Key>Description</m:Key><m:Value>{code}</m:Value><m:ValueType>string</m:ValueType></m:List>"
        "</m:Properties>"
    )


def _event(name: str, guid: str, when: str) -> str:
    return (
        f"<m:List><m:Key>{name}</m:Key>"
        f"<m:Properties><m:Key>GUID</m:Key><m:Value>{guid}</m:Value><m:ValueType>string</m:ValueType></m:Properties>"
        f"<m:Properties><m:Key>DateTime</m:Key><m:Value>{when}</m:Value><m:ValueType>dateTime</m:ValueType></m:Properties>"
        "</m:List>"
    )


class _Resp:
    def __init__(self, text: str, status_code: int = 200):
        self.text = text
        self.status_code = status_code


def _doc_type_in(body: str) -> str:
    m = re.search(r"<m:Key>DocumentType</m:Key><m:Value>(\w+)</m:Value>", body)
    assert m, body
    return m.group(1)


class _FakeCSE:
    """Знает документ `number` только под типом `real_type` (без учёта регистра)."""

    def __init__(self, number: str, real_type: str, *, delete_error: str | None = None):
        self.number = number
        self.real_type = real_type.lower()
        self.delete_error = delete_error
        self.calls: list[tuple[str, str]] = []

    def __call__(self, url, content, headers, timeout):
        body = content.decode() if isinstance(content, bytes) else content
        method = re.search(r"<soap:Body><m:(\w+)>", body).group(1)
        doc_type = _doc_type_in(body)
        self.calls.append((method, doc_type))
        found = doc_type.lower() == self.real_type
        if method == "Tracking":
            inner = _event("Создан", "g-1", "2026-10-28T10:00:00") if found else _error_props("04020")
            return _Resp(_envelope("Tracking", f"<m:List><m:Key>{self.number}</m:Key>{inner}</m:List>"))
        if method == "GetFormsForDocuments":
            if found:
                pdf = base64.b64encode(b"%PDF-1.4 test").decode()
                inner = f"<m:Fields><m:Key>BData</m:Key><m:Value>{pdf}</m:Value></m:Fields>"
            else:
                inner = _error_props("04020")
            return _Resp(_envelope("GetFormsForDocuments", f"<m:List><m:Key>{self.number}</m:Key>{inner}</m:List>"))
        if method == "DeleteDocuments":
            if not found:
                inner = _error_props("04020")
            elif self.delete_error:
                inner = _error_props(self.delete_error)
            else:
                inner = ("<m:Properties><m:Key>DeleteDocuments</m:Key>"
                         f"<m:Value>Документ № {self.number} успешно отменен.</m:Value></m:Properties>")
            return _Resp(_envelope("DeleteDocuments", f"<m:List><m:Key>{doc_type}</m:Key>{inner}</m:List>"))
        raise AssertionError(method)


def _run(fake: _FakeCSE, fn):
    with patch("app.modules.carriers.api_clients.cse.httpx.post", fake):
        return fn(CSEAPIClient())


@pytest.mark.parametrize(("number", "expected"), [
    (WAYBILL, ("Waybill", "Order")),
    (ORDER, ("Order", "Waybill")),
    ("CSE-001", ("Order", "Waybill")),
    ("", ("Order", "Waybill")),
])
def test_doc_types_by_number_shape(number, expected):
    assert _doc_types_for(number) == expected


class TestTracking:
    def test_waybill_number_tracked_as_waybill_in_one_call(self):
        fake = _FakeCSE(WAYBILL, "Waybill")
        events = _run(fake, lambda c: c.tracking(WAYBILL, CREDS))
        assert [e["guid"] for e in events] == ["g-1"]
        assert fake.calls == [("Tracking", "Waybill")]

    def test_order_number_tracked_as_order_in_one_call(self):
        fake = _FakeCSE(ORDER, "Order")
        events = _run(fake, lambda c: c.tracking(ORDER, CREDS))
        assert [e["guid"] for e in events] == ["g-1"]
        assert fake.calls == [("Tracking", "Order")]

    def test_falls_back_to_other_type_on_04020(self):
        # Номер «как у накладной», а в CSE это Заказ — второй запрос с Order.
        fake = _FakeCSE(WAYBILL, "Order")
        events = _run(fake, lambda c: c.tracking(WAYBILL, CREDS))
        assert [e["guid"] for e in events] == ["g-1"]
        assert fake.calls == [("Tracking", "Waybill"), ("Tracking", "Order")]

    def test_unknown_number_returns_empty_after_both_types(self):
        fake = _FakeCSE(WAYBILL, "Nothing")
        assert _run(fake, lambda c: c.tracking(WAYBILL, CREDS)) == []
        assert fake.calls == [("Tracking", "Waybill"), ("Tracking", "Order")]


class TestPrintForm:
    def test_waybill_number_printed_as_waybill(self):
        fake = _FakeCSE(WAYBILL, "Waybill")
        assert _run(fake, lambda c: c.get_print_form(WAYBILL, CREDS)).startswith(b"%PDF")
        assert fake.calls == [("GetFormsForDocuments", "waybill")]

    def test_order_number_printed_as_order(self):
        fake = _FakeCSE(ORDER, "Order")
        assert _run(fake, lambda c: c.get_print_form(ORDER, CREDS)).startswith(b"%PDF")
        assert fake.calls == [("GetFormsForDocuments", "order")]

    def test_falls_back_to_other_type_on_04020(self):
        fake = _FakeCSE(WAYBILL, "Order")
        assert _run(fake, lambda c: c.get_print_form(WAYBILL, CREDS)).startswith(b"%PDF")
        # waybill: с Name и без Name → 04020; затем order с Name — успех.
        assert [t for _, t in fake.calls] == ["waybill", "waybill", "order"]

    def test_not_found_raises_with_code(self):
        fake = _FakeCSE(WAYBILL, "Nothing")
        with pytest.raises(RuntimeError, match="code=04020"):
            _run(fake, lambda c: c.get_print_form(WAYBILL, CREDS))
        assert len(fake.calls) == 4


class TestDelete:
    def _delete(self, fake, number, **kw):
        return _run(fake, lambda c: c.delete_document(number, "причина", "Novex", "+77000000000", CREDS, **kw))

    def test_waybill_number_cancelled_as_waybill(self):
        fake = _FakeCSE(WAYBILL, "Waybill")
        assert self._delete(fake, WAYBILL) is True
        assert fake.calls == [("DeleteDocuments", "Waybill")]

    def test_order_number_cancelled_as_order(self):
        fake = _FakeCSE(ORDER, "Order")
        assert self._delete(fake, ORDER) is True
        assert fake.calls == [("DeleteDocuments", "Order")]

    def test_falls_back_to_other_type_on_04020(self):
        fake = _FakeCSE(WAYBILL, "Order")
        assert self._delete(fake, WAYBILL) is True
        assert fake.calls == [("DeleteDocuments", "Waybill"), ("DeleteDocuments", "Order")]

    def test_other_error_is_final_no_retry(self):
        # Дочерняя накладная заказа-распределения: CSE требует отменить заказ.
        fake = _FakeCSE(WAYBILL, "Waybill", delete_error=f"Для данной накладной необходимо отменить заказ  {ORDER}")
        assert self._delete(fake, WAYBILL) is False
        assert fake.calls == [("DeleteDocuments", "Waybill")]

    def test_explicit_document_type_skips_guessing(self):
        fake = _FakeCSE(ORDER, "Order")
        assert self._delete(fake, ORDER, document_type="Order") is True
        fake2 = _FakeCSE(ORDER, "Waybill")
        assert self._delete(fake2, ORDER, document_type="Order") is False
        assert fake2.calls == [("DeleteDocuments", "Order")]

    def test_transport_error_returns_false(self):
        def boom(*a, **k):
            raise ConnectionError("down")
        with patch("app.modules.carriers.api_clients.cse.httpx.post", boom):
            ok = CSEAPIClient().delete_document(WAYBILL, "r", "c", "p", CREDS)
        assert ok is False


# ── Поиск накладной по нашему ClientNumber (безопасный повтор отправки) ──────


def _lookup_response(inner: str) -> str:
    return _envelope("Tracking", f"<m:List><m:Key>NOVEX-000030</m:Key>{inner}</m:List>")


def _props(**kw) -> str:
    return "".join(
        f"<m:Properties><m:Key>{k}</m:Key><m:Value>{v}</m:Value><m:ValueType>string</m:ValueType></m:Properties>"
        for k, v in kw.items()
    )


class TestFindByClientNumber:
    def _find(self, text):
        captured = {}

        def fake(url, content, headers, timeout):
            captured["body"] = content.decode()
            return _Resp(text)

        with patch("app.modules.carriers.api_clients.cse.httpx.post", fake):
            return CSEAPIClient().find_invoice_by_reference("NOVEX-000030", CREDS), captured["body"]

    def test_request_searches_strictly_by_client_number(self):
        _, body = self._find(_lookup_response(_error_props("04020")))
        assert "<m:Key>NumberType</m:Key><m:Value>ClientNumber</m:Value>" in body
        assert "<m:Key>OnlySelectedType</m:Key><m:Value>true</m:Value>" in body
        assert "<m:Key>DocumentType</m:Key><m:Value>Waybill</m:Value>" in body
        assert "<m:List><m:Key>NOVEX-000030</m:Key></m:List>" in body

    def test_found_returns_cse_number(self):
        number, _ = self._find(_lookup_response(_props(DocumentType="Waybill", Number=WAYBILL, DeletionMark="false")))
        assert number == WAYBILL

    def test_not_found_returns_none(self):
        assert self._find(_lookup_response(_error_props("04020")))[0] is None

    def test_marked_for_deletion_is_ignored(self):
        assert self._find(_lookup_response(_props(Number=WAYBILL, DeletionMark="true")))[0] is None

    def test_other_error_raises(self):
        with pytest.raises(RuntimeError, match="02010"):
            self._find(_lookup_response(_error_props("02010")))


def test_create_invoice_without_pdf_skips_print_form():
    client = CSEAPIClient()
    with (
        patch.object(CSEAPIClient, "create_waybill", return_value=WAYBILL),
        patch.object(CSEAPIClient, "get_print_form") as print_form,
    ):
        result = client.create_invoice({"order_id": 1, "with_pdf": False}, CREDS)
        assert result.waybill_number == WAYBILL and result.waybill_pdf_bytes is None
        print_form.assert_not_called()
        client.create_invoice({"order_id": 1}, CREDS)
        print_form.assert_called_once()


def test_gateway_create_is_not_retried_after_protocol_error():
    """После обрыва соединения шлюз мог уже создать накладную — сам вызов не повторяем."""
    import httpx

    from app.core.carrier_gateway_client import CarrierGatewayClient

    gw = CarrierGatewayClient.__new__(CarrierGatewayClient)
    gw._base_url, gw._secret = "http://gw.invalid", "s"
    gw._client = MagicMock()
    gw._client.post.side_effect = httpx.RemoteProtocolError("server disconnected")
    with pytest.raises(httpx.RemoteProtocolError):
        gw.create_invoice("cse", {"order_id": 1}, CREDS)
    assert gw._client.post.call_count == 1

    gw._client = MagicMock()
    gw._client.post.side_effect = [httpx.RemoteProtocolError("stale"), MagicMock(status_code=200)]
    with patch("app.core.carrier_gateway_client.httpx.Client", return_value=gw._client):
        gw.test_connection("cse", CREDS)  # чтение — повтор по-прежнему разрешён
    assert gw._client.post.call_count == 2
