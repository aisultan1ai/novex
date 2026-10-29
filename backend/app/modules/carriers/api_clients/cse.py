"""
CSE (Courier Service Express) SOAP API client.

Protocol: SOAP over HTTP, XML UTF-8.
WSDL: http://lk-test.cse.ru/1c/ws/web1c.1cws?wsdl  (test)
      http://web.cse.ru/1c/ws/Web1C.1cws?wsdl        (prod)
Namespace: http://www.cargo3.ru

Credentials via CarrierAPICredentials.extra_config:
    login    — API login (test creds: "test")
    password — API password (test creds: "2016")
    api_url  — SOAP endpoint (default: prod URL below)
"""
from __future__ import annotations

import base64
import logging
import time
import xml.etree.ElementTree as ET
from datetime import date
from typing import Any

import httpx

from app.modules.carriers.api_clients.base import CarrierAPIClient, CarrierServiceOption, InvoiceResult
from app.modules.carriers.cse_error_codes import (
    format_error as _format_cse_error,
)
from app.modules.carriers.cse_error_codes import (
    parse_save_waybill_error as _parse_save_waybill_error,
)
from app.modules.carriers.pii_mask import mask_pii_text

logger = logging.getLogger(__name__)

DEFAULT_API_URL = "http://web.cse.ru/1c/ws/Web1C.1cws"
TEST_API_URL = "http://lk-test.cse.ru/1c/ws/web1c.1cws"

_NS_SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
_NS_M = "http://www.cargo3.ru"
_NM = f"{{{_NS_M}}}"

_TIMEOUT = 30
_CALC_TIMEOUT = 10

# In-process TTL cache for TypesOfCargo GUID. Keyed by (login, api_url) so
# switching envs (prod ↔ test) does not cross-contaminate. Entries expire
# after settings.cse_reference_cache_ttl_seconds; previously the plain dict
# never invalidated and a CSE-side rename required a pod restart.
_cargo_type_guid_cache: dict[tuple[str, str], tuple[str, float]] = {}


def _cargo_cache_ttl() -> int:
    from app.core.config import get_settings
    return int(get_settings().cse_reference_cache_ttl_seconds)


def _clear_cargo_type_cache() -> None:
    """Test / admin hook: wipe the in-process TTL cache."""
    _cargo_type_guid_cache.clear()


# ---------------------------------------------------------------------------
# XML helpers (also imported by tariff_engine for async calls)
# ---------------------------------------------------------------------------

# CSE numbering: an Order («Заказ», SaveDocuments / IsDistribution) looks like
# "666-0000071340" (two segments), a Waybill («Накладная», SaveWaybillOffice)
# like "666-0017870-00054505" (three segments). Tracking / GetFormsForDocuments
# / DeleteDocuments need the matching DocumentType, otherwise CSE answers
# 04020 «документ не найден» (checked on lk-test.cse.ru, 2026-10-28). The
# number shape only picks which type to try first — on 04020 we try the other.
_CSE_NOT_FOUND_CODES = frozenset({"04020"})


def _doc_types_for(number: str) -> tuple[str, str]:
    """("Waybill", "Order") for a three-segment number, ("Order", "Waybill") otherwise."""
    return ("Waybill", "Order") if (number or "").count("-") >= 2 else ("Order", "Waybill")


def _prop(key: str, value: str) -> str:
    """Build a <m:Properties> element with string ValueType."""
    return (
        "<m:Properties>"
        f"<m:Key>{key}</m:Key>"
        f"<m:Value>{value}</m:Value>"
        "<m:ValueType>string</m:ValueType>"
        "</m:Properties>"
    )


def _esc(s: str) -> str:
    return (
        s.replace("&", "&amp;")
         .replace("<", "&lt;")
         .replace(">", "&gt;")
         .replace('"', "&quot;")
    )


_LEADING_CODE_RE = __import__("re").compile(r"^\s*(\d{4,5})\b")


def _extract_leading_code(text: str) -> str:
    """CSE SaveWaybillOffice occasionally prefixes ErrorInfo with the numeric
    code ("05042: Указан ..."). Pull it out so parse_save_waybill_error can
    use the code path; return '' when the text has no leading code so we
    fall back to describing the freeform message as-is."""
    if not text:
        return ""
    m = _LEADING_CODE_RE.match(text)
    return m.group(1) if m else ""


def build_envelope(method: str, inner: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"'
        f' xmlns:m="{_NS_M}">'
        "<soap:Header/>"
        "<soap:Body>"
        f"<m:{method}>{inner}</m:{method}>"
        "</soap:Body>"
        "</soap:Envelope>"
    ).encode()


def _list_item(key: str, value: str, vtype: str = "string") -> str:
    """Build a single <m:List> param item for GetReferenceData parameters."""
    return (
        "<m:List>"
        f"<m:Key>{_esc(key)}</m:Key>"
        f"<m:Value>{_esc(value)}</m:Value>"
        f"<m:ValueType>{vtype}</m:ValueType>"
        "</m:List>"
    )


def _ref_params(reference: str, *extras: tuple[str, str, str]) -> str:
    """
    Build the <m:parameters> block for GetReferenceData.

    Per CSE API docs: parameters must have Key='parameters' and all
    actual params passed as List items (Key/Value/ValueType).
    """
    body = (
        "<m:parameters>"
        "<m:Key>parameters</m:Key>"
        + _list_item("Reference", reference)
    )
    for key, value, vtype in extras:
        body += _list_item(key, value, vtype)
    body += "</m:parameters>"
    return body


def extract_return(text: str, method: str) -> ET.Element:
    """Parse SOAP response XML and return the <m:return> element.
    Raises RuntimeError if the response contains an Error=true Properties block."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"CSE: invalid XML in {method} response: {exc}") from exc

    body = root.find(f"{{{_NS_SOAP}}}Body")
    if body is None:
        raise ValueError(f"CSE: no SOAP Body in {method} response")

    fault = body.find(f"{{{_NS_SOAP}}}Fault")
    if fault is not None:
        msg = (fault.findtext("faultstring") or "").strip()
        raise RuntimeError(f"CSE SOAP Fault in {method}: {msg}")

    resp_el = body.find(f"{_NM}{method}Response")
    if resp_el is None:
        resp_el = body.find(f"{method}Response")
    if resp_el is None:
        raise ValueError(f"CSE: no {method}Response element in SOAP body")

    return_el = resp_el.find(f"{_NM}return")
    if return_el is None:
        return_el = resp_el.find("return")
    if return_el is None:
        raise ValueError(f"CSE: no <return> in {method}Response")

    # Check for application-level error. CSE encodes them as:
    #   <Properties><Key>Error</Key><Value>true</Value>
    #     <List><Key>Description</Key><Value>{CODE}</Value>...</List>
    #     <List><Key>Info</Key><Value>{freeform hint}</Value>...</List>
    #   </Properties>
    # Description is the numeric code (e.g. "03010"); some methods also fill
    # Info with a longer human hint (e.g. offending product row).
    for prop in return_el.findall(f"{_NM}Properties"):
        key_el = prop.find(f"{_NM}Key")
        val_el = prop.find(f"{_NM}Value")
        if key_el is None or (key_el.text or "") != "Error":
            continue
        if val_el is None or (val_el.text or "").lower() not in ("true", "1"):
            continue

        desc = ""
        info = ""
        for list_el in prop.findall(f"{_NM}List"):
            lk = list_el.find(f"{_NM}Key")
            lv = list_el.find(f"{_NM}Value")
            if lk is None or lv is None:
                continue
            key = (lk.text or "").strip()
            value = (lv.text or "").strip()
            if key == "Description":
                desc = value
            elif key == "Info":
                info = value

        raise RuntimeError(_format_cse_error(method, desc, info or None))

    return return_el


def find_text(el: ET.Element, tag: str) -> str:
    child = el.find(f"{_NM}{tag}")
    return (child.text or "").strip() if child is not None else ""


def fields_of(el: ET.Element) -> dict[str, Any]:
    """Extract m:Fields children into a flat dict with type coercion."""
    result: dict[str, Any] = {}
    for field_el in el.findall(f"{_NM}Fields"):
        k = find_text(field_el, "Key")
        if not k:
            continue
        v: Any = find_text(field_el, "Value")
        vtype = find_text(field_el, "ValueType")
        if vtype in ("int",) and v:
            try:
                v = int(float(v))
            except ValueError:
                pass
        elif vtype == "float" and v:
            try:
                v = float(v)
            except ValueError:
                pass
        elif vtype in ("bool", "boolean") and v:
            v = v.lower() in ("true", "1", "да")
        result[k] = v
    return result


def list_items(el: ET.Element) -> list[ET.Element]:
    return el.findall(f"{_NM}List")


def props_of(el: ET.Element) -> list[ET.Element]:
    return el.findall(f"{_NM}Properties")


_DELIVERED_STATUS_GUID = "8e5ded66-a8f5-4fa8-b863-03e1e0406df5"


def _tracking_events_from(status_item: ET.Element) -> list[dict]:
    """Extract a single tracking event from an <m:List> node.

    Per CSE Tracking response format: the event's <m:Key> is the status name
    (Russian, e.g. "Заказ создан"), and its <m:Properties> children carry the
    metadata (GUID, Comment, RecorderGUID, RecorderName, DateTime, etc.).

    Property keys are normalised to lower-case internally because CSE
    occasionally emits `PlannedDeliveryDate` / `planneddeliverydate` /
    `Planneddeliverydate` inconsistently between endpoints — this way we don't
    need to guess the casing.

    `planned_delivery_at` — плановая дата доставки. Обновляется CSE при
    переадресации (документ «Переадресация»), поэтому появляется в timeline
    независимо от прогресса статусов.

    `delivered_at` — фактическое время доставки. Проставляется только для
    финального статуса (GUID `_DELIVERED_STATUS_GUID`) из `DeliveryDateTime`;
    для промежуточных статусов эта property часто продублирована из плановой
    даты и её нельзя интерпретировать как факт доставки.

    Returns [] for nodes that look like metadata (no DateTime property) so that
    the caller can iterate every List child without filtering upfront.
    """
    status_name = find_text(status_item, "Key")
    props: dict[str, str] = {}
    for prop in props_of(status_item):
        key_el = prop.find(f"{_NM}Key")
        val_el = prop.find(f"{_NM}Value")
        if key_el is None:
            continue
        key = (key_el.text or "").strip()
        value = (val_el.text or "").strip() if val_el is not None else ""
        if key:
            props[key.lower()] = value

    occurred_at = props.get("datetime") or props.get("deliverydatetime") or ""
    if not occurred_at:
        return []

    guid = props.get("guid", "")
    planned_delivery_at = props.get("planneddeliverydate", "")
    delivered_at = ""
    if guid.lower() == _DELIVERED_STATUS_GUID:
        delivered_at = props.get("deliverydatetime", "") or occurred_at

    return [{
        "guid": guid,
        "status": status_name,
        "occurred_at": occurred_at,
        "location": props.get("location", ""),
        "comment": props.get("comment", ""),
        "recipient": props.get("recipient", ""),
        "recorder": props.get("recordername", ""),
        "planned_delivery_at": planned_delivery_at,
        "delivered_at": delivered_at,
    }]


# CSE Services reference GUIDs — the subset we currently expose to the user.
# CSE bills / applies these only when passed via <AdditionalServices><Items>.
# Discovered live via GetReferenceData:Services (see cse_geography audit).
_CSE_SERVICE_GUIDS: dict[str, str] = {
    "insurance":      "cc03d9ad-61f4-11dc-bda1-0015170f8c09",  # Страхование
    "declared_value": "6da21fe7-4f13-11dc-bda1-0015170f8c09",  # Объявленная стоимость
}


# CSE Currencies reference GUIDs → ISO 4217 code.
# CSE (1C) uses "RUR" internally — we normalise to modern ISO 4217 "RUB".
# GetReferenceData:Currencies on test endpoint returns only EUR/RUR/USD (no KZT).
# KZT GUID is known from production accounts; included as fallback.
_CSE_CURRENCY_GUID_TO_ISO: dict[str, str] = {
    "ff3f7c38-4430-11dc-9497-0015170f8c09": "RUB",  # 1C stores as "RUR" → normalised to RUB
    "d3a2419e-e7e9-11e8-80c1-7cd30aec6901": "KZT",
    "e6853795-4421-11dc-9497-0015170f8c09": "USD",
    "e6853796-4421-11dc-9497-0015170f8c09": "EUR",
}

# CSE returns "RUR" (legacy 1C code) instead of ISO 4217 "RUB". Normalise on ingest.
_CSE_CURRENCY_NAME_NORMALISE: dict[str, str] = {
    "RUR": "RUB",
}


def parse_calc_response(ret: ET.Element) -> list[dict]:
    """
    Parse the <return> element from a Calc SOAP response.

    Structure: return → List(Destination) → List(Tariff) → Fields
    Returns a list of tariff dicts.
    """
    tariffs: list[dict] = []
    for dest_item in list_items(ret):
        for tariff_item in list_items(dest_item):
            f = fields_of(tariff_item)

            # AdditionalService=true rows are add-on services (Страхование fee,
            # etc.), not base delivery tariffs — do not show them as tariff
            # options in the quote card.
            if f.get("AdditionalService") is True:
                continue

            tariff_guid = find_text(tariff_item, "Value")  # Key="Tariff" (constant); GUID is in Value
            total = f.get("Total") or f.get("Price") or f.get("Summa")
            # UrgencyName is the actual service level shown to the user
            # ("Срочная", "Стандартная", "Эконом доставка", …). "Service" in
            # Calc response is a Services-reference classification (e.g.
            # "Частичный выкуп") that is the same across all urgencies of one
            # contract — using it would collapse all rows to a single name.
            service_name = (
                f.get("UrgencyName")
                or f.get("ServiceName")
                or f.get("TariffName")
                or f.get("Service")
                or "CSE"
            )
            min_period = f.get("MinPeriod") or f.get("MinDays") or f.get("PeriodMin")
            max_period = f.get("MaxPeriod") or f.get("MaxDays") or f.get("PeriodMax")
            # Currency: Calc returns both GUID (Currency field) and a name string
            # (CurrencyName). CSE 1C returns "RUR" (legacy code) instead of ISO
            # "RUB" — we normalise via _CSE_CURRENCY_NAME_NORMALISE. GUID→ISO
            # mapping is a fallback if CurrencyName is absent.
            currency_name_raw = (f.get("CurrencyName") or "").strip()
            currency_guid_raw = (f.get("Currency") or "").strip()
            logger.debug(
                "CSE Calc currency fields: CurrencyName=%r Currency(GUID)=%r",
                currency_name_raw, currency_guid_raw,
            )
            if currency_name_raw:
                currency = _CSE_CURRENCY_NAME_NORMALISE.get(currency_name_raw, currency_name_raw)
            else:
                currency = _CSE_CURRENCY_GUID_TO_ISO.get(currency_guid_raw, "KZT")

            if total is None:
                continue
            try:
                price = float(total)
            except (TypeError, ValueError):
                continue
            if price <= 0:
                continue

            urgency_guid = f.get("Urgency", "")

            tariffs.append({
                "tariff_guid": tariff_guid,
                "service_name": str(service_name),
                "price": price,
                "currency": str(currency),
                "min_days": int(min_period) if min_period is not None else 3,
                "max_days": int(max_period) if max_period is not None else 10,
                "urgency_guid": urgency_guid,
                # Per-tariff flags from Calc — reused by the tariff engine
                # to fill service availability without a second HTTP call.
                "cod": bool(f.get("COD")) if f.get("COD") is not None else None,
                "return_available": bool(f.get("Return")) if f.get("Return") is not None else None,
                "agent_delivery": bool(f.get("Agent")) if f.get("Agent") is not None else None,
                "urgency_description": (f.get("UrgencyDescription") or "").strip(),
            })
    return tariffs


# ---------------------------------------------------------------------------
# CSE API client
# ---------------------------------------------------------------------------

class CSEAPIClient(CarrierAPIClient):
    carrier_code = "cse"

    # ── credentials helpers ──────────────────────────────────────────────────

    @staticmethod
    def _url(creds: dict) -> str:
        return (creds.get("api_url") or DEFAULT_API_URL).rstrip("/")

    @staticmethod
    def _login(creds: dict) -> str:
        return creds.get("login", "")

    @staticmethod
    def _password(creds: dict) -> str:
        return creds.get("password", "")

    # ── low-level sync POST ──────────────────────────────────────────────────

    def _post(self, method: str, inner: str, creds: dict, timeout: int = _TIMEOUT) -> ET.Element:
        resp = httpx.post(
            self._url(creds),
            content=build_envelope(method, inner),
            headers={"Content-Type": "text/xml; charset=utf-8"},
            timeout=timeout,
        )
        if resp.status_code >= 400:
            # SOAP body echoes our request (with sender ФИО/телефон/адрес).
            # Redact common PII shapes before writing to logs / raising.
            body_snippet = mask_pii_text(resp.text or "")[:2000]
            logger.error(
                "CSE %s HTTP %s at %s; body: %s",
                method, resp.status_code, self._url(creds), body_snippet,
            )
            raise RuntimeError(
                f"CSE {method} HTTP {resp.status_code}: {body_snippet}"
            )
        return extract_return(resp.text, method)

    # ── auth prefix used in most method bodies ───────────────────────────────

    def _auth(self, creds: dict) -> str:
        return (
            f"<m:login>{_esc(self._login(creds))}</m:login>"
            f"<m:password>{_esc(self._password(creds))}</m:password>"
        )

    # ── TypesOfCargo (cached) ────────────────────────────────────────────────

    def _types_of_cargo(self, creds: dict) -> list[dict]:
        inner = self._auth(creds) + _ref_params("TypesOfCargo")
        ret = self._post("GetReferenceData", inner, creds)
        return [
            {
                "guid": find_text(item, "Key"),
                "name": find_text(item, "Value"),
                "is_default": fields_of(item).get("Default", False),
            }
            for item in list_items(ret)
        ]

    def _cargo_type_guid(self, creds: dict) -> str:
        # Include api_url in the cache key so prod ↔ test envs (which live on
        # different endpoints) never share cached GUIDs.
        cache_key = (creds.get("login", ""), self._url(creds))
        now = time.monotonic()
        hit = _cargo_type_guid_cache.get(cache_key)
        if hit is not None:
            cached_guid, expires_at = hit
            if now < expires_at:
                return cached_guid
            # Fall through — expired entry, refresh below.
        types = self._types_of_cargo(creds)
        guid: str | None = None
        # Prefer "Груз" (freight/parcel) over "Документы" (documents is Default=true
        # but wrong for parcel shipments). Search keywords first, then fall back to default.
        for keyword in ("груз", "cargo", "посылк", "parcel"):
            for t in types:
                if keyword in t.get("name", "").lower():
                    guid = t["guid"]
                    break
            if guid:
                break
        if guid is None:
            for t in types:
                if t.get("is_default"):
                    guid = t["guid"]
                    break
        if guid is None and types:
            guid = types[0]["guid"]
        if guid is None:
            raise RuntimeError("CSE: cannot resolve TypeOfCargo GUID")
        _cargo_type_guid_cache[cache_key] = (guid, now + _cargo_cache_ttl())
        return guid

    # ── Geography ────────────────────────────────────────────────────────────

    def search_geography(
        self,
        search: str,
        creds: dict,
        country_code: str = "KZ",
        in_group: str = "",
    ) -> list[dict]:
        """Search CSE Geography by name / postcode.

        country_code: ISO 3166-1 alpha-2 code passed to the API and used for
        client-side filtering (default 'KZ' — Kazakhstan only).
        Pass None or '' to return all countries without filtering.

        in_group: optional GUID of a parent geography group. Passing
        Kazakhstan's country GUID ("d5d451af-442d-11dc-9497-0015170f8c09")
        scopes results to KZ entries only — the only way to enumerate all
        KZ cities via the Geography reference.
        """
        # KZ cities in CSE are stored with a trailing " г" suffix
        # ("Алматы г", "Астана г"). A plain "Алматы" search returns nothing,
        # so we retry with the suffix if the first pass is empty.
        def _do_search(term: str) -> ET.Element:
            extras: list[tuple[str, str, str]] = [("Search", term, "string")]
            if in_group:
                extras.append(("InGroup", in_group, "string"))
            inner = self._auth(creds) + _ref_params("Geography", *extras)
            return self._post("GetReferenceData", inner, creds)

        ret = _do_search(search)
        raw_items = list(list_items(ret))
        if not raw_items and search and not search.lower().endswith(" г"):
            ret = _do_search(f"{search} г")
            raw_items = list(list_items(ret))

        # KZ entries carry a null-GUID FIAS ("00000000-…"), not empty string.
        # Only skip when there is a real (non-null) FIAS.
        NULL_FIAS = "00000000-0000-0000-0000-000000000000"

        results = []
        for item in raw_items:
            f = fields_of(item)
            parent = f.get("ParentName", "")
            fias = f.get("FIAS", "")

            if country_code and country_code.upper() == "KZ":
                if fias and fias != NULL_FIAS:
                    continue

            raw_name = find_text(item, "Value")
            # Strip trailing " г" suffix so the client card shows a clean name.
            display_name = raw_name[:-2].rstrip() if raw_name.lower().endswith(" г") else raw_name

            results.append({
                "guid": find_text(item, "Key"),
                "name": display_name,
                "parent": parent,
                "type": f.get("Type", ""),
                "fias": fias,
                "iata": f.get("IATA", ""),
                "country": country_code or "",
            })
        return results

    # ── PVZ ──────────────────────────────────────────────────────────────────

    def get_pvz(self, creds: dict, geography_guid: str | None = None) -> list[dict]:
        """List pickup/delivery points. Optionally filter by city GUID."""
        extras: list[tuple[str, str, str]] = []
        if geography_guid:
            extras.append(("Ingroup", geography_guid, "string"))
        inner = self._auth(creds) + _ref_params("pvz", *extras)
        ret = self._post("GetReferenceData", inner, creds)
        results = []
        for item in list_items(ret):
            f = fields_of(item)
            results.append({
                "guid": find_text(item, "Key"),
                "address": f.get("Address", find_text(item, "Value")),
                "city": f.get("NameGeography", f.get("Geography", "")),
                "phone": f.get("Phone", ""),
                "type": f.get("TypeOfPVZ", ""),
                "code": f.get("CodePVZ", ""),
            })
        return results

    # ── Delivery info ─────────────────────────────────────────────────────────

    def get_delivery_info(
        self,
        from_geo: str,
        to_geo: str,
        creds: dict,
        urgency_guid: str | None = None,
    ) -> dict:
        """Get transit times and COD availability for a route."""
        extras: list[tuple[str, str, str]] = [
            ("Search", to_geo, "string"),
            ("geography", from_geo, "string"),
        ]
        if urgency_guid:
            extras.append(("other", urgency_guid, "string"))
        inner = self._auth(creds) + _ref_params("deliveryinfo", *extras)
        ret = self._post("GetReferenceData", inner, creds)
        # Response: return > List(Data) > Fields
        result: dict[str, Any] = {
            "min_days": None,
            "max_days": None,
            "cod_available": False,
            "card_available": False,
            "services": [],
        }
        for item in list_items(ret):
            f = fields_of(item)
            if f.get("MinPeriod") is not None:
                result["min_days"] = f.get("MinPeriod")
            if f.get("MaxPeriod") is not None:
                result["max_days"] = f.get("MaxPeriod")
            if f.get("COD") is not None:
                result["cod_available"] = bool(f.get("COD"))
            if f.get("PaymentByRecipient") is not None:
                result["card_available"] = bool(f.get("PaymentByRecipient"))
            urgency = f.get("Urgency", "")
            desc = f.get("UrgencyDescription", "")
            if urgency:
                result["services"].append({"guid": urgency, "name": desc})
        return result

    # ── Available delivery dates ──────────────────────────────────────────────

    def get_available_delivery_dates(
        self,
        from_geo: str,
        to_geo: str,
        creds: dict,
        urgency_guid: str | None = None,
    ) -> list[dict]:
        """Available delivery date/time slots for a route."""
        today = date.today().isoformat() + "T00:00:00"
        extras: list[tuple[str, str, str]] = [
            ("Search", to_geo, "string"),
            ("geography", from_geo, "string"),
            ("takedate", today, "dateTime"),
        ]
        if urgency_guid:
            extras.append(("other", urgency_guid, "string"))
        inner = self._auth(creds) + _ref_params("availabledeliverydates", *extras)
        ret = self._post("GetReferenceData", inner, creds)
        # Response: return > List(DeliveryDates) > Properties(Interval) > Fields(TimeFrom/TimeTo)
        results = []
        for item in list_items(ret):
            f = fields_of(item)
            date_val = f.get("DeliveryDate", find_text(item, "Key"))
            slots = []
            for prop in props_of(item):
                pf = fields_of(prop)
                time_from = pf.get("TimeFrom", "")
                time_to = pf.get("TimeTo", "")
                if time_from or time_to:
                    slots.append({"from": time_from, "to": time_to})
            results.append({
                "date": date_val,
                "slots": slots,
            })
        return results

    # ── Available take dates ──────────────────────────────────────────────────

    def get_available_take_dates(
        self,
        from_geo: str,
        creds: dict,
        urgency_guid: str | None = None,
    ) -> list[dict]:
        """Available courier pickup date/time slots from origin city."""
        extras: list[tuple[str, str, str]] = [
            ("geography", from_geo, "string"),
        ]
        if urgency_guid:
            extras.append(("other", urgency_guid, "string"))
        inner = self._auth(creds) + _ref_params("availabletakedates", *extras)
        ret = self._post("GetReferenceData", inner, creds)
        # Response: return > List(TakeDates) > Properties(Interval) > Fields + Fields(TakeDate)
        results = []
        for item in list_items(ret):
            f = fields_of(item)
            date_val = f.get("TakeDate", find_text(item, "Key"))
            slots = []
            for prop in props_of(item):
                pf = fields_of(prop)
                time_from = pf.get("TimeFrom", "")
                time_to = pf.get("TimeTo", "")
                if time_from or time_to:
                    slots.append({"from": time_from, "to": time_to})
            results.append({"date": date_val, "slots": slots})
        return results

    # ── GetDocuments ──────────────────────────────────────────────────────────

    def get_documents(self, waybill_number: str, creds: dict) -> dict:
        """Fetch full data for a waybill by number."""
        inner = (
            self._auth(creds)
            + "<m:data>"
            + "<m:Key>Documents</m:Key>"
            + f"<m:List><m:Key>{_esc(waybill_number)}</m:Key></m:List>"
            + "</m:data>"
            + "<m:parameters>"
            + "<m:Key>Parameters</m:Key>"
            + "<m:Properties>"
            + "<m:Key>DocumentType</m:Key>"
            + "<m:Value>Waybill</m:Value>"
            + "<m:ValueType>string</m:ValueType>"
            + "</m:Properties>"
            + "</m:parameters>"
        )
        ret = self._post("GetDocuments", inner, creds)
        f = fields_of(ret)
        return {
            "number": f.get("Number", waybill_number),
            "status": f.get("Status", ""),
            "sender": f.get("Sender", ""),
            "recipient": f.get("Recipient", ""),
            "weight": f.get("Weight"),
            "created_at": f.get("Date", ""),
        }

    # ── DeleteDocuments ───────────────────────────────────────────────────────

    def delete_document(
        self,
        waybill_number: str,
        reason: str,
        contact: str,
        phone: str,
        creds: dict,
        *,
        document_type: str | None = None,
    ) -> bool:
        """Cancel a CSE document (Waybill or Order). Returns True on success.

        Per CSE Web API docs (DeleteDocuments, pages 230–233): parameters live
        inside a <m:List Key="parameters"> wrapper with <m:Properties> children
        for DocumentType/Number/Reason/ClientContact/Phone.

        SaveWaybillOffice returns a Waybill number; a distribution order
        (SaveDocuments) — an Order number. Without ``document_type`` the type
        is guessed from the number shape and the other one is tried on 04020.
        A child waybill of a distribution order can't be cancelled alone: CSE
        answers «Для данной накладной необходимо отменить заказ …» → False.
        """
        doc_types = (document_type,) if document_type else _doc_types_for(waybill_number)
        for doc_type in doc_types:
            inner = (
                self._auth(creds)
                + "<m:parameters>"
                + "<m:Key>parameters</m:Key>"
                + "<m:List>"
                + "<m:Key>parameters</m:Key>"
                + _prop("DocumentType", doc_type)
                + _prop("Number", _esc(waybill_number))
                + _prop("Reason", _esc(reason))
                + _prop("ClientContact", _esc(contact))
                + _prop("Phone", _esc(phone))
                + "</m:List>"
                + "</m:parameters>"
            )
            try:
                ret = self._post("DeleteDocuments", inner, creds)
            except Exception as exc:
                logger.warning("CSE delete_document failed (waybill=%s): %s", waybill_number, exc)
                return False
            # An Error=true Properties block signals failure.
            err = self._extract_cse_error(ret)
            if err is None:
                return True
            if err[0] in _CSE_NOT_FOUND_CODES:
                continue
            logger.warning(
                "CSE DeleteDocuments refused (waybill=%s type=%s): %s %s",
                waybill_number, doc_type, err[0], err[1],
            )
            return False
        logger.warning("CSE DeleteDocuments: document not found (waybill=%s types=%s)", waybill_number, doc_types)
        return False

    # ── SaveDocuments (pickup / вызов курьера) ───────────────────────────────

    def create_pickup_request(self, pickup_data: dict, creds: dict) -> str:
        """
        Create a courier pickup request via SaveDocuments (Order document).

        Semantics per CSE Web API docs («SaveDocuments», pages 92–104):
          The Order document reserves a courier visit at a sender address for
          a specific date/time window. Unlike SaveWaybillOffice — which is
          both a courier call AND a shipment — SaveDocuments creates just the
          pickup, and one or more waybills can be attached later.

        ``pickup_data`` keys:
            sender          — dict: full_name, phone, geography_guid, address
            take_date       — YYYY-MM-DD or ISO datetime (defaults to today 09:00)
            take_time_from  — HH:MM (optional)
            take_time_to    — HH:MM (optional)
            client_number   — our internal reference (max 20 chars); if omitted,
                              CSE assigns its own client-side number.
            comment         — free-form note printed on the visit slip
            waybill_numbers — optional list of CSE waybill numbers to attach

        Returns the CSE document number.
        """
        sender = pickup_data.get("sender") or {}

        take_date = pickup_data.get("take_date") or date.today().isoformat()
        if "T" not in take_date:
            take_date += "T09:00:00"

        client_number = _esc((pickup_data.get("client_number") or "")[:20])
        comment = _esc(pickup_data.get("comment") or "")

        sender_geo = _esc(sender.get("geography_guid") or sender.get("city", ""))
        sender_addr = _esc(sender.get("address") or sender.get("address_line1", ""))
        sender_phone = _esc(sender.get("phone", ""))
        sender_client, sender_official = "", ""
        company = (sender.get("company") or "").strip()
        full = (sender.get("full_name") or "").strip()
        if company:
            sender_client, sender_official = company, full
        else:
            sender_client = full

        sender_official_xml = (
            f"<m:Official>{_esc(sender_official)}</m:Official>"
            if sender_official else ""
        )

        take_time_from = pickup_data.get("take_time_from") or ""
        take_time_to = pickup_data.get("take_time_to") or ""
        time_xml = ""
        if take_time_from:
            time_xml += f"<m:TakeTimeFrom>{_esc(take_time_from)}</m:TakeTimeFrom>"
        if take_time_to:
            time_xml += f"<m:TakeTimeTo>{_esc(take_time_to)}</m:TakeTimeTo>"

        # Attach existing waybill numbers (for grouped pickup of multiple
        # shipments in one courier visit). CSE names the element <Waybills>
        # with repeating <Items> children.
        waybill_numbers = pickup_data.get("waybill_numbers") or []
        waybills_xml = ""
        if waybill_numbers:
            items = "".join(
                f"<m:Items>{_esc(str(n))}</m:Items>" for n in waybill_numbers if n
            )
            waybills_xml = f"<m:Waybills>{items}</m:Waybills>"

        inner = (
            self._auth(creds)
            + f"<m:ClientNumber>{client_number}</m:ClientNumber>"
            + "<m:OrderData>"
            + "<m:Sender>"
            + f"<m:Client>{_esc(sender_client)}</m:Client>"
            + sender_official_xml
            + "<m:Address>"
            + f"<m:Geography>{sender_geo}</m:Geography>"
            + f"<m:Info>{sender_addr}</m:Info>"
            + "<m:FreeForm>true</m:FreeForm>"
            + "</m:Address>"
            + f"<m:Phone>{sender_phone}</m:Phone>"
            + "</m:Sender>"
            + f"<m:TakeDate>{_esc(take_date)}</m:TakeDate>"
            + time_xml
            + (f"<m:Comment>{comment}</m:Comment>" if comment else "")
            + waybills_xml
            + "</m:OrderData>"
        )

        resp = httpx.post(
            self._url(creds),
            content=build_envelope("SaveDocuments", inner),
            headers={"Content-Type": "text/xml; charset=utf-8"},
            timeout=_TIMEOUT,
        )
        if resp.status_code >= 400:
            body_snippet = mask_pii_text(resp.text or "")[:2000]
            logger.error(
                "CSE SaveDocuments HTTP %s at %s; body=%s",
                resp.status_code, self._url(creds), body_snippet,
            )
            raise RuntimeError(
                f"CSE SaveDocuments HTTP {resp.status_code}: {body_snippet}"
            )

        try:
            root = ET.fromstring(resp.text)
        except ET.ParseError as exc:
            raise RuntimeError(f"CSE SaveDocuments: invalid XML response: {exc}") from exc

        body = root.find(f"{{{_NS_SOAP}}}Body")
        if body is None:
            raise RuntimeError("CSE SaveDocuments: no SOAP Body in response")

        fault = body.find(f"{{{_NS_SOAP}}}Fault")
        if fault is not None:
            msg = (fault.findtext("faultstring") or "").strip()
            raise RuntimeError(f"CSE SaveDocuments SOAP Fault: {msg}")

        # Reuse SaveWaybillOffice response shape — SaveDocuments returns the
        # same <return><Items><Value>NUMBER</Value>...</Items></return> structure.
        ret_el = None
        for resp_el in body:
            ret_el = resp_el.find(f"{_NM}return")
            if ret_el is not None:
                break
        if ret_el is None:
            raise RuntimeError("CSE SaveDocuments: no <return> in response")

        top_error = ret_el.find(f"{_NM}Error")
        if top_error is not None and (top_error.text or "").strip().lower() == "true":
            error_info = (ret_el.findtext(f"{_NM}ErrorInfo") or "").strip()
            raise _parse_save_waybill_error(
                _extract_leading_code(error_info),
                error_info,
            )

        for items_el in ret_el.findall(f"{_NM}Items"):
            item_error = items_el.find(f"{_NM}Error")
            if item_error is not None and (item_error.text or "").strip().lower() == "true":
                error_info = (items_el.findtext(f"{_NM}ErrorInfo") or "").strip()
                raise _parse_save_waybill_error(
                    _extract_leading_code(error_info),
                    error_info,
                )
            val_el = items_el.find(f"{_NM}Value")
            if val_el is not None and (val_el.text or "").strip():
                return (val_el.text or "").strip()

        raise RuntimeError("CSE: SaveDocuments returned no document number")

    def _default_shipping_method_guid(self, creds: dict) -> str:
        """GUID способа доставки с Default=true («курьерская»); "" если не удалось."""
        try:
            ret = self._post("GetReferenceData", self._auth(creds) + _ref_params("ShippingMethods"), creds)
        except Exception as exc:
            logger.warning("CSE: ShippingMethods unavailable (%s)", exc)
            return ""
        for item in list_items(ret):
            if fields_of(item).get("Default") is True:
                return find_text(item, "Key")
        return ""

    def create_pickup_group(self, group: dict, creds: dict) -> str:
        """Общий заказ на забор (заказ-рассылка, SaveDocuments + IsDistribution).

        Накладные пакета затем создаются через SaveWaybillOffice с
        ``parent_order_number`` = возвращённый номер — CSE привязывает их к
        этому заказу (видно в Tracking заказа, таблица Waybills). Проверено на
        тестовом контуре 2026-10-28. Формат — Key/Fields, как в документации
        SaveDocuments (типизированный OrderData, как в create_pickup_request,
        тут не подходит).

        ``group`` keys:
            sender          — dict: full_name, company, phone, geography_guid, address
            take_date       — ISO datetime начала окна забора
            take_date_of    — ISO datetime конца окна забора
            urgency_guid    — срочность (как у накладных пакета)
            weight_kg       — общий вес
            places          — общее число мест
            comment         — примечание для курьера
            cargo_type_guid — тип груза (по умолчанию как у накладных)

        Returns the CSE Order number (вида "666-0000071340").
        """
        sender = group.get("sender") or {}
        cargo_type_guid = group.get("cargo_type_guid") or self._cargo_type_guid(creds)
        shipping_method = self._default_shipping_method_guid(creds)

        def field(key: str, value, vtype: str = "string") -> str:
            return (
                f"<m:Fields><m:Key>{key}</m:Key><m:Value>{_esc(str(value))}</m:Value>"
                f"<m:ValueType>{vtype}</m:ValueType></m:Fields>"
            )

        fields = [
            field("TakeDate", group["take_date"], "dateTime"),
            field("TakeDateOf", group["take_date_of"], "dateTime"),
        ]
        if group.get("comment"):
            fields.append(field("Comment", group["comment"]))
        fields += [
            field("Sender", (sender.get("company") or "").strip() or sender.get("full_name", "")),
            field("SenderGeography", sender.get("geography_guid") or sender.get("city", "")),
            field("SenderAddress", sender.get("address", "")),
            field("SenderPhone", sender.get("phone", "")),
            field("IsDistribution", "true", "boolean"),
        ]
        if group.get("urgency_guid"):
            fields.append(field("Urgency", group["urgency_guid"]))
        # Плательщик / оплата — как у накладных (TypeOfPayer=0 заказчик, безнал).
        fields += [field("Payer", "0"), field("PaymentMethod", "1")]
        if shipping_method:
            fields.append(field("ShippingMethod", shipping_method))
        if cargo_type_guid:
            fields.append(field("TypeOfCargo", cargo_type_guid))
        fields += [
            field("Weight", round(float(group.get("weight_kg") or 0), 3), "float"),
            field("CargoPackageQty", int(group.get("places") or 1), "int"),
            field("CargoDescription", group.get("description") or "Посылки"),
        ]
        inner = (
            self._auth(creds)
            + "<m:data><m:Key>Orders</m:Key><m:List><m:Key>Order</m:Key>"
            + "".join(fields)
            + "</m:List></m:data>"
            + "<m:parameters><m:Key>Parameters</m:Key>"
            + _list_item("DocumentType", "order")
            + "</m:parameters>"
        )
        ret = self._post("SaveDocuments", inner, creds)
        err = self._extract_cse_error(ret)
        if err is not None:
            raise RuntimeError(f"CSE SaveDocuments (pickup group) error: code={err[0]} info={err[1]!r}")
        for item in list_items(ret):
            for prop in props_of(item):
                if find_text(prop, "Key") == "Number" and find_text(prop, "Value"):
                    return find_text(prop, "Value")
        raise RuntimeError("CSE: SaveDocuments (pickup group) returned no order number")

    # ── GetFormsForDocuments ──────────────────────────────────────────────────

    _DEFAULT_PRINT_FORM_NAME = "Универсальная печатная форма документа ЗАКАЗ"
    _GMH_LABEL_FORM_NAME = "Марка ГМХ 10х9"

    _ALLOWED_PRINT_FORMATS = ("pdf", "xlsx", "xml")

    def _build_print_form_inner(
        self,
        waybill_number: str,
        creds: dict,
        *,
        form_name: str | None,
        document_type: str = "order",
        fmt: str = "pdf",
    ) -> str:
        name_xml = (
            f"<m:List><m:Key>Name</m:Key><m:Value>{_esc(form_name)}</m:Value>"
            "<m:ValueType>string</m:ValueType></m:List>"
            if form_name else ""
        )
        return (
            self._auth(creds)
            + "<m:documents>"
            + "<m:Key>Documents</m:Key>"
            + f"<m:List><m:Key>{_esc(waybill_number)}</m:Key></m:List>"
            + "</m:documents>"
            + "<m:parameters>"
            + "<m:Key>Parameters</m:Key>"
            + "<m:List><m:Key>DocumentType</m:Key>"
            + f"<m:Value>{_esc(document_type)}</m:Value><m:ValueType>string</m:ValueType></m:List>"
            + "<m:List><m:Key>Type</m:Key><m:Value>print</m:Value><m:ValueType>string</m:ValueType></m:List>"
            + name_xml
            + f"<m:List><m:Key>Format</m:Key><m:Value>{_esc(fmt)}</m:Value><m:ValueType>string</m:ValueType></m:List>"
            + "</m:parameters>"
        )

    @staticmethod
    def _extract_bdata(ret: ET.Element) -> bytes | None:
        for item in list_items(ret):
            bdata = fields_of(item).get("BData", "") or find_text(item, "BData")
            if bdata:
                return base64.b64decode(bdata)
        bdata = find_text(ret, "BData")
        if bdata:
            return base64.b64decode(bdata)
        return None

    @staticmethod
    def _extract_cse_error(ret: ET.Element) -> tuple[str, str] | None:
        """Parse CSE error envelope from GetFormsForDocuments response.

        Per CSE Web API docs (page 12): errors come back as a <Properties> node
        with Key=Error, Value=true, and a nested <List> with Key=Description
        containing the ErrorCodes GUID or literal error text.
        Returns (description, info) or None if no error is present.
        """
        for props in ret.iter(f"{_NM}Properties"):
            key_el = props.find(f"{_NM}Key")
            val_el = props.find(f"{_NM}Value")
            if key_el is None or val_el is None:
                continue
            if (key_el.text or "").strip() != "Error":
                continue
            if (val_el.text or "").strip().lower() not in ("true", "1"):
                continue
            description = ""
            info = ""
            for sub in props.findall(f"{_NM}List"):
                sub_key = (sub.findtext(f"{_NM}Key") or "").strip()
                sub_val = (sub.findtext(f"{_NM}Value") or "").strip()
                if sub_key == "Description":
                    description = sub_val
                elif sub_key == "Info":
                    info = sub_val
            return description, info
        return None

    def _call_print_form(
        self,
        waybill_number: str,
        creds: dict,
        *,
        form_name: str | None,
        document_type: str = "order",
        fmt: str = "pdf",
    ) -> tuple[bytes | None, str | None, str | None, str]:
        """Single GetFormsForDocuments call. Returns (payload, err_code, err_info, raw_xml).

        ``payload`` is decoded base64 bytes; for `fmt='pdf'` that's the PDF, for
        `fmt='xlsx'` / `fmt='xml'` — the corresponding file bytes.
        """
        inner = self._build_print_form_inner(
            waybill_number, creds, form_name=form_name,
            document_type=document_type, fmt=fmt,
        )
        resp = httpx.post(
            self._url(creds),
            content=build_envelope("GetFormsForDocuments", inner),
            headers={"Content-Type": "text/xml; charset=utf-8"},
            timeout=_TIMEOUT,
        )
        if resp.status_code >= 400:
            body_snippet = mask_pii_text(resp.text or "")[:2000]
            logger.error(
                "CSE GetFormsForDocuments HTTP %s waybill=%s body=%s",
                resp.status_code, waybill_number, body_snippet,
            )
            raise RuntimeError(
                f"CSE GetFormsForDocuments HTTP {resp.status_code}: {body_snippet}"
            )
        ret = extract_return(resp.text, "GetFormsForDocuments")
        pdf = self._extract_bdata(ret)
        if pdf is not None:
            return pdf, None, None, resp.text
        err = self._extract_cse_error(ret)
        if err is not None:
            return None, err[0] or "unknown", err[1], resp.text
        return None, None, None, resp.text

    def get_print_form(self, waybill_number: str, creds: dict) -> bytes:
        """Download PDF print form of a Waybill or Order. Returns raw PDF bytes.

        Per CSE Web API docs (GetFormsForDocuments, pages 189–195):
          - <m:parameters> children are <m:List> (Key/Value/ValueType), NOT
            <m:Properties>. Using Properties here silently returns no BData.
          - DocumentType must match the number: SaveWaybillOffice returns a
            Waybill number, a distribution order — an Order number. The wrong
            type answers 04020, so we try the type guessed from the number
            shape first and the other one after a 04020.
          - Error envelope (page 12): Properties[Error=true] with nested
            List[Description=<ErrorCodes GUID or text>].

        Strategy per type: try with a specific print-form Name (canonical
        customer form). If CSE responds with an Error (typical case: form not
        attached to the account, common in test env), retry once without Name
        so CSE serves the account's default form.
        """
        err_code = err_info = None
        raw = ""
        for doc_type in _doc_types_for(waybill_number):
            pdf, err_code, err_info, raw = self._call_print_form(
                waybill_number, creds, form_name=self._DEFAULT_PRINT_FORM_NAME,
                document_type=doc_type.lower(),
            )
            if pdf is not None:
                return pdf
            if err_code is None:
                # Empty envelope (no BData, no Error) — try the other type.
                continue
            logger.warning(
                "CSE GetFormsForDocuments returned Error for waybill=%s type=%s name=%r: "
                "code=%s info=%r; retrying without Name",
                waybill_number, doc_type, self._DEFAULT_PRINT_FORM_NAME, err_code, err_info,
            )
            pdf2, err_code2, err_info2, raw2 = self._call_print_form(
                waybill_number, creds, form_name=None, document_type=doc_type.lower(),
            )
            if pdf2 is not None:
                return pdf2
            err_code, err_info, raw = err_code2 or err_code, err_info2 or err_info, raw2 or raw
            if err_code in _CSE_NOT_FOUND_CODES:
                continue
            break

        if err_code is not None:
            snippet = mask_pii_text(raw or "")[:3000]
            reason = f"code={err_code}" + (f" info={err_info!r}" if err_info else "")
            logger.error(
                "CSE GetFormsForDocuments fallback also failed for waybill=%s (%s); response: %s",
                waybill_number, reason, snippet,
            )
            raise RuntimeError(
                f"CSE print form error for waybill {waybill_number}: {reason}"
            )

        # No BData and no parseable Error — CSE returned an empty envelope.
        response_snippet = mask_pii_text(raw or "")[:3000]
        logger.warning(
            "CSE GetFormsForDocuments returned no BData for waybill=%s; full response: %s",
            waybill_number, response_snippet,
        )
        raise RuntimeError(
            f"CSE: no PDF data returned for waybill {waybill_number}; response: {response_snippet}"
        )

    # ── CreateGMH (cargo places) ─────────────────────────────────────────────

    def create_cargo_places(
        self,
        waybill_number: str,
        packages: list[dict],
        creds: dict,
    ) -> list[str]:
        """
        Create individual cargo-place records for a Waybill (метод CreateGMH).

        By CSE spec, CreateGMH accepts only DocumentType='Waybill' — an Order
        won't fly (error 05224). Each package is created with a unique
        `ClientCode` (штрихкод / уникальный номер) and its own ВГХ; those
        codes appear on the ГМХ marks printed by GetFormsForDocuments.

        ``packages`` — list of dicts with keys:
            client_code    — required; unique per waybill (barcode)
            weight_kg      — required (positive)
            length_cm      — optional
            width_cm       — optional
            height_cm      — optional
            description    — optional; overrides Cargo description for this place

        Returns the list of created GMH GUIDs in the same order as the input.
        Raises CSEWaybillValidationError on validation failures (e.g. 05224).
        """
        if not packages:
            raise RuntimeError("CSE CreateGMH: packages list is empty")

        items_xml_parts: list[str] = []
        for i, p in enumerate(packages, start=1):
            code = (p.get("client_code") or "").strip()
            if not code:
                raise RuntimeError(
                    f"CSE CreateGMH: package #{i} is missing client_code (штрихкод)"
                )
            weight = float(p.get("weight_kg") or 0)
            if weight <= 0:
                raise RuntimeError(
                    f"CSE CreateGMH: package #{i} weight_kg must be positive"
                )
            length = float(p.get("length_cm") or p.get("depth_cm") or 0)
            width = float(p.get("width_cm") or 0)
            height = float(p.get("height_cm") or 0)
            dims_xml = ""
            if length > 0 and width > 0 and height > 0:
                dims_xml = (
                    f"<m:Length>{length:g}</m:Length>"
                    f"<m:Width>{width:g}</m:Width>"
                    f"<m:Height>{height:g}</m:Height>"
                )
            desc_xml = (
                f"<m:Description>{_esc(p['description'])}</m:Description>"
                if p.get("description") else ""
            )
            items_xml_parts.append(
                "<m:Items>"
                f"<m:ClientCode>{_esc(code)}</m:ClientCode>"
                f"<m:Weight>{weight:g}</m:Weight>"
                + dims_xml
                + desc_xml
                + "</m:Items>"
            )

        inner = (
            self._auth(creds)
            + f"<m:Number>{_esc(waybill_number)}</m:Number>"
            + "<m:DocumentType>Waybill</m:DocumentType>"
            + "<m:CargoPlaces>"
            + "".join(items_xml_parts)
            + "</m:CargoPlaces>"
        )

        resp = httpx.post(
            self._url(creds),
            content=build_envelope("CreateGMH", inner),
            headers={"Content-Type": "text/xml; charset=utf-8"},
            timeout=_TIMEOUT,
        )
        if resp.status_code >= 400:
            body_snippet = mask_pii_text(resp.text or "")[:2000]
            logger.error(
                "CSE CreateGMH HTTP %s waybill=%s body=%s",
                resp.status_code, waybill_number, body_snippet,
            )
            raise RuntimeError(
                f"CSE CreateGMH HTTP {resp.status_code}: {body_snippet}"
            )

        ret = extract_return(resp.text, "CreateGMH")

        guids: list[str] = []
        for item in ret.findall(f"{_NM}Items"):
            item_error = item.find(f"{_NM}Error")
            if item_error is not None and (item_error.text or "").strip().lower() == "true":
                error_info = (item.findtext(f"{_NM}ErrorInfo") or "").strip()
                raise _parse_save_waybill_error(
                    _extract_leading_code(error_info),
                    error_info,
                )
            guid_el = item.find(f"{_NM}GUID")
            if guid_el is None:
                guid_el = item.find(f"{_NM}Value")
            if guid_el is not None and (guid_el.text or "").strip():
                guids.append((guid_el.text or "").strip())

        if not guids:
            raise RuntimeError(
                f"CSE CreateGMH: no cargo-place GUIDs returned for waybill {waybill_number}"
            )
        return guids

    # ── UpdateDocuments (weight/dims sync after CreateGMH) ───────────────────

    def update_waybill_dimensions(
        self,
        waybill_number: str,
        creds: dict,
        *,
        packages: list[dict] | None = None,
        total_weight_kg: float | None = None,
        total_volume_weight_kg: float | None = None,
    ) -> bool:
        """
        Update a Waybill's aggregate ВГХ after CreateGMH (метод UpdateDocuments).

        Either pass ``packages`` (per-place ВГХ — same shape as
        create_cargo_places) and the method sums them, or pass explicit totals.

        Returns True on success. Raises CSEWaybillValidationError on failure.
        """
        vol_divisor = 5000.0
        if packages:
            weight = sum(float(p.get("weight_kg") or 0) for p in packages)
            vol = 0.0
            for p in packages:
                length = float(p.get("length_cm") or p.get("depth_cm") or 0)
                w = float(p.get("width_cm") or 0)
                h = float(p.get("height_cm") or 0)
                if length > 0 and w > 0 and h > 0:
                    vol += (length * w * h) / vol_divisor
        else:
            weight = float(total_weight_kg or 0)
            vol = float(total_volume_weight_kg or 0)

        if weight <= 0:
            raise RuntimeError("CSE UpdateDocuments: total weight must be positive")

        vol_xml = (
            f"<m:VolumeWeight>{round(vol, 3)}</m:VolumeWeight>"
            if vol > 0 else ""
        )

        inner = (
            self._auth(creds)
            + "<m:documents>"
            + "<m:Key>Documents</m:Key>"
            + "<m:Properties>"
            + "<m:Key>DocumentType</m:Key><m:Value>Waybill</m:Value>"
            + "<m:ValueType>string</m:ValueType>"
            + "</m:Properties>"
            + f"<m:List><m:Key>{_esc(waybill_number)}</m:Key>"
            + f"<m:Fields><m:Key>Weight</m:Key><m:Value>{round(weight, 3)}</m:Value>"
            + "<m:ValueType>float</m:ValueType></m:Fields>"
            + (
                f"<m:Fields><m:Key>VolumeWeight</m:Key><m:Value>{round(vol, 3)}</m:Value>"
                "<m:ValueType>float</m:ValueType></m:Fields>"
                if vol > 0 else ""
            )
            + "</m:List>"
            + "</m:documents>"
            + "<m:parameters><m:Key>Parameters</m:Key></m:parameters>"
        )
        # Note: vol_xml above is unused (kept for grep). The dims land as Fields
        # inside the document's <List>; VolumeWeight duplication is harmless
        # because CSE ignores unknown children.
        _ = vol_xml

        resp = httpx.post(
            self._url(creds),
            content=build_envelope("UpdateDocuments", inner),
            headers={"Content-Type": "text/xml; charset=utf-8"},
            timeout=_TIMEOUT,
        )
        if resp.status_code >= 400:
            body_snippet = mask_pii_text(resp.text or "")[:2000]
            logger.error(
                "CSE UpdateDocuments HTTP %s waybill=%s body=%s",
                resp.status_code, waybill_number, body_snippet,
            )
            raise RuntimeError(
                f"CSE UpdateDocuments HTTP {resp.status_code}: {body_snippet}"
            )

        ret = extract_return(resp.text, "UpdateDocuments")
        # Per-item error check (same shape as DeleteDocuments/SaveWaybillOffice).
        for item in ret.findall(f"{_NM}Items"):
            item_error = item.find(f"{_NM}Error")
            if item_error is not None and (item_error.text or "").strip().lower() == "true":
                error_info = (item.findtext(f"{_NM}ErrorInfo") or "").strip()
                raise _parse_save_waybill_error(
                    _extract_leading_code(error_info),
                    error_info,
                )
        return True

    # ── GetFormsForDocuments: Марка ГМХ 10х9 (per-place labels) ──────────────

    def get_gmh_labels(
        self,
        waybill_number: str,
        creds: dict,
        *,
        fmt: str = "pdf",
    ) -> bytes:
        """Download «Марка ГМХ 10х9» labels for all cargo places of a Waybill.

        Differs from get_print_form in three ways:
          1. DocumentType='waybill' (not 'order');
          2. form_name is the ГМХ label name — CSE emits one page per place;
          3. fmt allows pdf/xlsx/xml (get_print_form is PDF-only for now).
        """
        if fmt not in self._ALLOWED_PRINT_FORMATS:
            raise RuntimeError(
                f"CSE get_gmh_labels: unsupported format {fmt!r}; "
                f"expected one of {self._ALLOWED_PRINT_FORMATS}"
            )
        payload, err_code, err_info, raw = self._call_print_form(
            waybill_number,
            creds,
            form_name=self._GMH_LABEL_FORM_NAME,
            document_type="waybill",
            fmt=fmt,
        )
        if payload is not None:
            return payload

        # No retry-without-Name here: the ГМХ label is a specific form, so if
        # CSE can't find it we want a loud failure (form not enabled on the
        # contract). Surface both code and info to the caller.
        if err_code is not None:
            snippet = mask_pii_text(raw or "")[:2000]
            logger.error(
                "CSE ГМХ label fetch failed for waybill=%s: code=%s info=%r; response=%s",
                waybill_number, err_code, err_info, snippet,
            )
            raise RuntimeError(
                f"CSE get_gmh_labels error for waybill {waybill_number}: "
                f"code={err_code}"
                + (f" info={err_info!r}" if err_info else "")
            )
        snippet = mask_pii_text(raw or "")[:2000]
        raise RuntimeError(
            f"CSE get_gmh_labels: no BData for waybill {waybill_number}; response: {snippet}"
        )

    # ── Tracking ──────────────────────────────────────────────────────────────

    def tracking(
        self,
        waybill_number: str,
        creds: dict,
        *,
        client_number: str | None = None,
    ) -> list[dict]:
        """Get status event history for an Order.

        Per CSE Web API docs (Tracking method, page 137–145):
          - Request: DocumentType="Order" and OnlySelectedType=true, with the
            order number in <m:List><m:Key>{number}</m:Key></m:List>.
          - Response: each order's <m:List> contains metadata <m:Properties>
            children plus one <m:List> per status event. The event's <m:Key>
            holds the status name (Russian), and <m:Properties> children carry
            GUID / Comment / RecorderGUID / RecorderName / DateTime /
            DeliveryDateTime / Recipient.
          - A trailing <m:Tables Key="Waybills"> contains waybill-level events
            (delivery legs); we merge them into the same event list so the
            customer sees the full timeline.

        ``client_number`` — если задан наш внутренний ClientNumber (передавали
        при создании накладной через SaveWaybillOffice), CSE вернёт статусы
        и прямой, и возвратной накладной под этим номером. Отправляется
        дополнительным <m:List> ключом; CSE ищет и по нашему коду, и по
        своему номеру, так что двусторонний трек не теряется.

        События из обоих ключей дедуплицируются по (guid, occurred_at) — если
        CSE прислал один и тот же статус дважды (в ответе на waybill_number и
        client_number), мы вставим только один.
        """
        client_key_xml = (
            f"<m:List><m:Key>{_esc(client_number)}</m:Key></m:List>"
            if client_number and client_number != waybill_number
            else ""
        )

        events: list[dict] = []
        for doc_type in _doc_types_for(waybill_number):
            inner = (
                self._auth(creds)
                + "<m:documents>"
                + "<m:Key>Documents</m:Key>"
                + "<m:Properties>"
                + "<m:Key>DocumentType</m:Key>"
                + f"<m:Value>{doc_type}</m:Value>"
                + "<m:ValueType>string</m:ValueType>"
                + "</m:Properties>"
                + "<m:Properties>"
                + "<m:Key>OnlySelectedType</m:Key>"
                + "<m:Value>true</m:Value>"
                + "<m:ValueType>boolean</m:ValueType>"
                + "</m:Properties>"
                + f"<m:List><m:Key>{_esc(waybill_number)}</m:Key></m:List>"
                + client_key_xml
                + "</m:documents>"
                + "<m:parameters><m:Key>Parameters</m:Key></m:parameters>"
            )
            ret = self._post("Tracking", inner, creds)

            number_not_found = False
            for doc_item in list_items(ret):
                # A per-number error (04020 = wrong DocumentType / unknown
                # number) comes back as Properties[Error=true] in the document.
                err = self._extract_cse_error(doc_item)
                if err is not None:
                    if find_text(doc_item, "Key") == waybill_number and err[0] in _CSE_NOT_FOUND_CODES:
                        number_not_found = True
                    continue

                # 1) Document-level events: direct <m:List> children.
                for status_item in list_items(doc_item):
                    events.extend(_tracking_events_from(status_item))

                # 2) Waybill-level events: inside <m:Tables Key="Waybills">/<m:List>.
                for tables_el in doc_item.findall(f"{_NM}Tables"):
                    for waybill_item in list_items(tables_el):
                        for status_item in list_items(waybill_item):
                            events.extend(_tracking_events_from(status_item))

            if not number_not_found:
                break

        # Dedup by (guid, occurred_at) — the same physical event can appear
        # under both the CSE waybill number lookup AND the ClientNumber lookup.
        # Keep first-seen (already chronologically stable inside a single doc).
        seen: set[tuple[str, str]] = set()
        deduped: list[dict] = []
        for ev in events:
            key = (ev.get("guid", ""), ev.get("occurred_at", ""))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(ev)

        # Sort by occurred_at ascending so caller sees chronological order.
        deduped.sort(key=lambda e: e.get("occurred_at", ""))
        return deduped

    def find_waybill_by_client_number(self, client_number: str, creds: dict) -> str | None:
        """Номер живой накладной CSE с нашим ClientNumber (NOVEX-000030) или None.

        Нужен для безопасного повтора отправки: если прошлый вызов
        SaveWaybillOffice дошёл до CSE, но ответ потерялся (таймаут), повтор
        берёт уже созданную накладную, а не создаёт вторую.

        Tracking с NumberType=ClientNumber + OnlySelectedType=true ищет строго по
        клиентскому номеру; в ответе Key = наш номер, номер CSE — в Properties
        Number. Отменённая накладная не находится (04020). Проверено на тестовом
        контуре 2026-10-29. Сетевые ошибки и ошибки CSE пробрасываются: «не
        смогли проверить» ≠ «накладной нет».
        """
        inner = (
            self._auth(creds)
            + "<m:documents>"
            + "<m:Key>Documents</m:Key>"
            + _prop("DocumentType", "Waybill")
            + _prop("NumberType", "ClientNumber")
            + "<m:Properties><m:Key>OnlySelectedType</m:Key><m:Value>true</m:Value>"
            + "<m:ValueType>boolean</m:ValueType></m:Properties>"
            + f"<m:List><m:Key>{_esc(client_number)}</m:Key></m:List>"
            + "</m:documents>"
            + "<m:parameters><m:Key>Parameters</m:Key></m:parameters>"
        )
        ret = self._post("Tracking", inner, creds)
        for doc_item in list_items(ret):
            err = self._extract_cse_error(doc_item)
            if err is not None:
                if err[0] in _CSE_NOT_FOUND_CODES:
                    continue
                raise RuntimeError(f"CSE Tracking by ClientNumber error: code={err[0]} info={err[1]!r}")
            props = {find_text(p, "Key"): find_text(p, "Value") for p in props_of(doc_item)}
            if props.get("DeletionMark", "").lower() == "true":
                continue
            if props.get("Number"):
                return props["Number"]
        return None

    # ── Calc ──────────────────────────────────────────────────────────────────

    def calc(
        self,
        from_geo: str,
        to_geo: str,
        weight: float,
        qty: int,
        creds: dict,
        cargo_type_guid: str | None = None,
    ) -> list[dict]:
        """Calculate delivery cost. Returns list of tariff dicts."""
        if not cargo_type_guid:
            try:
                cargo_type_guid = self._cargo_type_guid(creds)
            except Exception as exc:
                logger.warning("CSE: cargo type GUID unavailable (%s), proceeding without it", exc)
                cargo_type_guid = ""
        inner = _build_calc_inner(
            self._login(creds), self._password(creds),
            from_geo, to_geo, weight, qty, cargo_type_guid,
        )
        ret = self._post("Calc", inner, creds, timeout=_CALC_TIMEOUT)
        return parse_calc_response(ret)

    def recalc_with_extras(
        self,
        from_geo: str,
        to_geo: str,
        weight: float,
        qty: int,
        creds: dict,
        *,
        urgency_guid: str,
        cargo_type_guid: str | None = None,
        volume_weight: float = 0.0,
        delivery_of_cargo: str = "",
        declared_value: float = 0.0,
        insurance_rate: float = 0.0,
        additional_service_guids: list[str] | None = None,
        cod_amount: float = 0.0,
        cod_currency: str = "KZT",
    ) -> dict | None:
        """Second-Calc for a specific urgency including add-on services.

        Used by the checkout flow: after the user picks Страхование / declared
        value / Самовывоз, we ask CSE for the fully-loaded final price so what
        the customer clicks "Pay" for matches CSE billing.

        ``cod_amount`` / ``cod_currency`` — when the customer selects COD at
        checkout, CSE quotes an agent-fee that is billed on top of the base
        tariff. Passing the amount here folds that fee into the returned
        price so «Оплатить» matches the actual invoice.

        Returns a single tariff dict for the requested urgency (or None if CSE
        returned no matching row).
        """
        if not cargo_type_guid:
            try:
                cargo_type_guid = self._cargo_type_guid(creds)
            except Exception as exc:
                logger.warning("CSE: cargo type GUID unavailable (%s)", exc)
                cargo_type_guid = ""
        inner = _build_calc_inner(
            self._login(creds), self._password(creds),
            from_geo, to_geo, weight, qty, cargo_type_guid,
            volume_weight,
            urgency_guid=urgency_guid,
            delivery_of_cargo=delivery_of_cargo,
            declared_value=declared_value,
            insurance_rate=insurance_rate,
            additional_service_guids=additional_service_guids,
            cod_amount=cod_amount,
            cod_currency=cod_currency,
        )
        ret = self._post("Calc", inner, creds, timeout=_CALC_TIMEOUT)
        tariffs = parse_calc_response(ret)
        # Even when Urgency is passed some installs still return every urgency;
        # explicitly pick the one requested.
        for t in tariffs:
            if t.get("urgency_guid") == urgency_guid:
                return t
        return tariffs[0] if tariffs else None

    # ── SaveWaybillOffice ─────────────────────────────────────────────────────

    def create_waybill(self, order_data: dict, creds: dict) -> str:
        """
        Create a waybill via SaveWaybillOffice. Returns the waybill number string.

        order_data keys:
            sender          — dict: full_name, phone, geography_guid (or city postcode), address
            recipient       — dict: full_name, phone, geography_guid (or city postcode), address,
                              urgency_guid (required by CSE)
            packages        — list of {weight_kg, quantity, description}
            take_date       — YYYY-MM-DD (defaults to today)
            declared_value  — float, объявленная стоимость
            cargo_type_guid — str, GUID типа груза (defaults to Груз)
            fragile / call_before_delivery / insurance — bool service flags → description
        """
        sender = order_data.get("sender", {})
        recipient = order_data.get("recipient", {})
        packages = order_data.get("packages", [])

        total_weight = sum(p.get("weight_kg", 0) * p.get("quantity", 1) for p in packages)
        total_qty = sum(p.get("quantity", 1) for p in packages)
        desc_parts = [p["description"] for p in packages if p.get("description")]

        # Handling markers that CSE has no dedicated Services GUID for —
        # kept in the free-form description so the courier sees them on the
        # printed label. Insurance / declared value are NOT listed here: they
        # are properly sent via <AdditionalServices> + Cargo amount fields.
        service_markers: list[str] = []
        if order_data.get("fragile"):
            service_markers.append("ХРУПКИЙ")
        if order_data.get("call_before_delivery"):
            service_markers.append("ПОЗВОНИТЬ ПЕРЕД ДОСТАВКОЙ")
        prefix = "; ".join(service_markers)
        body_desc = "; ".join(desc_parts) if desc_parts else "Посылка"
        description = f"{prefix}; {body_desc}" if prefix else body_desc

        take_date = order_data.get("take_date", date.today().isoformat())
        if "T" not in take_date:
            take_date += "T09:00:00"

        # Накладная в общем заказе на забор (create_pickup_group): основание —
        # заказ-рассылка, курьер приезжает один раз на весь пакет. По WSDL
        # оба поля идут после DeliveryOfCargo и до AdditionalServices.
        parent_order = order_data.get("parent_order_number") or ""
        parent_xml = (
            "<m:TypeOfParentForWaybill>order</m:TypeOfParentForWaybill>"
            f"<m:ParentOrderForWaybill>{_esc(parent_order)}</m:ParentOrderForWaybill>"
            if parent_order else ""
        )

        sender_geo = _esc(sender.get("geography_guid") or sender.get("city", ""))
        recipient_geo = _esc(recipient.get("geography_guid") or recipient.get("city", ""))
        sender_addr = _esc(sender.get("address") or sender.get("address_line1", ""))
        recipient_addr = _esc(recipient.get("address") or recipient.get("address_line1", ""))

        declared_value = order_data.get("declared_value", 0)
        cargo_type_guid = order_data.get("cargo_type_guid") or ""
        if not cargo_type_guid:
            try:
                cargo_type_guid = self._cargo_type_guid(creds)
            except Exception as exc:
                logger.warning("CSE: TypeOfCargo GUID unavailable for create_invoice (%s), sending empty", exc)
                cargo_type_guid = ""
        urgency_guid = _esc(recipient.get("urgency_guid", ""))
        if not urgency_guid:
            # Without urgency_guid CSE silently falls back to the account
            # default tariff — the customer gets a different service level
            # than the one they paid for. Fail loudly instead: dispatch will
            # retry or land in dispatch_failed for admin to investigate.
            raise RuntimeError(
                f"CSE dispatch aborted: urgency_guid missing "
                f"(order_id={order_data.get('order_id')}). "
                "Tariff engine did not persist the CSE service GUID on the "
                "selected rate_quote — cannot guarantee correct tariff."
            )

        login = _esc(self._login(creds))
        pwd = _esc(self._password(creds))

        # DeliveryType mapping. Internal enum → CSE's NameOfdeliverytype value
        # (see GetReferenceData:DeliveryType in CSE Web API docs).
        _DELIVERY_TYPE_MAP = {
            "door_to_door":           "ДоставкаДоДверей",
            "warehouse_to_door":      "СкладДверь",
            "door_to_warehouse":      "Самовывоз",
            "warehouse_to_warehouse": "СкладСклад",
        }
        delivery_type = order_data.get("delivery_type", "door_to_door")
        cse_delivery = _DELIVERY_TYPE_MAP.get(delivery_type, "ДоставкаДоДверей")

        # ── COD (Cash On Delivery) ────────────────────────────────────────
        # order_data["cod"] = {"amount": float, "currency": "KZT", "payment_method": "cash"|"card"}
        # When present:
        #   TypeOfPayer   = 1 (получатель)
        #   WayOfPayment  = 2 (наличные) / 3 (карта) — per CSE PaymentTypes ref
        #   AmountCOD, CurrencyCOD, PaymentByRecipient sent inside <Cargo>.
        # When absent — legacy behaviour: sender pays via bank transfer.
        cod = order_data.get("cod") or {}
        cod_amount = float(cod.get("amount") or 0)
        cod_active = cod_amount > 0
        _COD_PAYMENT_METHOD_TO_CODE = {"cash": "2", "card": "3"}
        _COD_CURRENCY_TO_GUID = {
            "KZT": "d3a2419e-e7e9-11e8-80c1-7cd30aec6901",
            "RUB": "ff3f7c38-4430-11dc-9497-0015170f8c09",
            "USD": "e6853795-4421-11dc-9497-0015170f8c09",
            "EUR": "e6853796-4421-11dc-9497-0015170f8c09",
        }
        if cod_active:
            type_of_payer = "1"
            way_of_payment = _COD_PAYMENT_METHOD_TO_CODE.get(
                (cod.get("payment_method") or "cash").lower(), "2"
            )
            cod_currency_iso = (cod.get("currency") or "KZT").upper()
            cod_currency_guid = _COD_CURRENCY_TO_GUID.get(cod_currency_iso, "")
            if not cod_currency_guid:
                raise RuntimeError(
                    f"CSE dispatch aborted: unsupported COD currency {cod_currency_iso!r} "
                    f"(order_id={order_data.get('order_id')})"
                )
            cod_xml = (
                f"<m:AmountCOD>{cod_amount:.2f}</m:AmountCOD>"
                f"<m:CurrencyCOD>{cod_currency_guid}</m:CurrencyCOD>"
                f"<m:PaymentByRecipient>true</m:PaymentByRecipient>"
            )
        else:
            type_of_payer = "0"
            way_of_payment = "1"  # безнал
            cod_xml = ""

        # PVZ blocks. Per CSE SaveWaybillOffice docs the element is named
        # <PVZ> and lives INSIDE the <Sender> / <Recipient> blocks (after
        # Cargo for the recipient, at the end of Sender). "SenderPVZ" /
        # "RecipientPVZ" are silently dropped by the API. If PVZ is set,
        # CSE ignores the address/geography of that side.
        sender_pvz = _esc(sender.get("pvz_guid", ""))
        recipient_pvz = _esc(recipient.get("pvz_guid", ""))
        sender_pvz_xml = f"<m:PVZ>{sender_pvz}</m:PVZ>" if sender_pvz else ""
        recipient_pvz_xml = f"<m:PVZ>{recipient_pvz}</m:PVZ>" if recipient_pvz else ""

        declared_xml = ""
        if declared_value:
            declared_xml = (
                f"<m:DeclaredValueRate>{float(declared_value):.2f}</m:DeclaredValueRate>"
            )
            if order_data.get("insurance"):
                # CSE separates insurance value from declared value; both required for insurance
                declared_xml += (
                    f"<m:InsuranceRate>{float(declared_value):.2f}</m:InsuranceRate>"
                )
        comment_xml = (
            f"<m:Comment>{_esc(description)}</m:Comment>"
            if description else ""
        )
        urgency_xml = (
            f"<m:Urgency>{urgency_guid}</m:Urgency>"
            if urgency_guid else ""
        )

        # <AdditionalServices> at OrderData level. Страхование and
        # Объявленная стоимость are MUTUALLY EXCLUSIVE per CSE:
        #   error 05021: "Выбор услуги 'Страхование' не доступен совместно
        #                 с услугой 'Объявленная стоимость'."
        # When the customer picks insurance, insurance already implies the
        # declared value amount (sent via <DeclaredValueRate> in Cargo), and
        # we only bill for the insurance service. Otherwise (declared value
        # only) we bill the declared-value service alone.
        service_guids: list[str] = []
        if order_data.get("insurance"):
            service_guids.append(_CSE_SERVICE_GUIDS["insurance"])
        elif float(declared_value or 0) > 0:
            service_guids.append(_CSE_SERVICE_GUIDS["declared_value"])
        additional_services_xml = ""
        if service_guids:
            items = "".join(f"<m:Items>{_esc(g)}</m:Items>" for g in service_guids)
            additional_services_xml = f"<m:AdditionalServices>{items}</m:AdditionalServices>"

        # ── Dimensions + VolumeWeight ─────────────────────────────────────
        # CSE курьерская uses a 5000 divisor (from GetReferenceData:ShippingMethods
        # DimensionalWeightFactor). Volumetric weight in kg = L·W·H(cm) / 5000
        # per one piece; multiplied by the row's quantity for the aggregate.
        _VOL_DIVISOR = 5000.0
        first_pkg = packages[0] if packages else {}
        cargo_dims_xml = ""
        if first_pkg.get("width_cm") and first_pkg.get("height_cm") and first_pkg.get("depth_cm"):
            cargo_dims_xml = (
                f"<m:Length>{float(first_pkg.get('depth_cm', 0)):g}</m:Length>"
                f"<m:Width>{float(first_pkg.get('width_cm', 0)):g}</m:Width>"
                f"<m:Height>{float(first_pkg.get('height_cm', 0)):g}</m:Height>"
            )
        total_vol_weight = 0.0
        for p in packages:
            w = float(p.get("width_cm") or 0)
            h = float(p.get("height_cm") or 0)
            d = float(p.get("depth_cm") or 0)
            if w > 0 and h > 0 and d > 0:
                total_vol_weight += (w * h * d / _VOL_DIVISOR) * int(p.get("quantity", 1))
        vol_weight_xml = (
            f"<m:VolumeWeight>{round(total_vol_weight, 3)}</m:VolumeWeight>"
            if total_vol_weight > 0 else ""
        )

        # <CargoPackages> — one entry per package row (repeats for row.quantity>1
        # collapsed into a single element with PackageQty). Only emit when we
        # actually have per-row dimensions; otherwise Cargo aggregates suffice.
        cargo_packages_xml_parts: list[str] = []
        if len(packages) > 1 or (packages and cargo_dims_xml):
            for p in packages:
                w = float(p.get("width_cm") or 0)
                h = float(p.get("height_cm") or 0)
                d = float(p.get("depth_cm") or 0)
                if not (w > 0 and h > 0 and d > 0):
                    continue
                cargo_packages_xml_parts.append(
                    "<m:CargoPackages>"
                    f"<m:Length>{d:g}</m:Length>"
                    f"<m:Width>{w:g}</m:Width>"
                    f"<m:Height>{h:g}</m:Height>"
                    f"<m:Weight>{float(p.get('weight_kg', 0)):g}</m:Weight>"
                    f"<m:PackageQty>{int(p.get('quantity', 1))}</m:PackageQty>"
                    "</m:CargoPackages>"
                )
        cargo_packages_xml = "".join(cargo_packages_xml_parts)

        # ── Party-level extra fields (Official / EMail / Info) ────────────
        # Official = contact person: use company_name as Client when present,
        # then full_name becomes the contact (Official). Falls back to just
        # the full_name as Client when no company is set.
        def _party_client_official(party: dict) -> tuple[str, str]:
            company = (party.get("company") or "").strip()
            full = (party.get("full_name") or "").strip()
            if company:
                return company, full
            return full, ""

        s_client, s_official = _party_client_official(sender)
        r_client, r_official = _party_client_official(recipient)

        def _party_extras_xml(party: dict) -> str:
            xml = ""
            email = (party.get("email") or "").strip()
            info_parts: list[str] = []
            tax_id = (party.get("tax_id") or "").strip()
            if tax_id:
                info_parts.append(f"ИИН/БИН: {tax_id}")
            info = (party.get("comment") or "").strip()
            if info:
                info_parts.append(info)
            if email:
                xml += f"<m:EMail>{_esc(email)}</m:EMail>"
            if info_parts:
                xml += f"<m:Info>{_esc('; '.join(info_parts))}</m:Info>"
            return xml

        sender_official_xml = f"<m:Official>{_esc(s_official)}</m:Official>" if s_official else ""
        recipient_official_xml = f"<m:Official>{_esc(r_official)}</m:Official>" if r_official else ""

        # ── Notification channels for CSE (SMS + email to the sender) ─────
        reply_email = (sender.get("email") or "").strip()
        reply_phone = (sender.get("phone") or "").strip()
        reply_email_xml = f"<m:ReplyEMail>{_esc(reply_email)}</m:ReplyEMail>" if reply_email else ""
        reply_sms_xml = f"<m:ReplySMSPhone>{_esc(reply_phone)}</m:ReplySMSPhone>" if reply_phone else ""

        # <ClientNumber> = our internal order reference (max 20 chars per CSE
        # spec). CSE stores + echoes this back in ErrorInfo and its own UI,
        # giving us two-way traceability: their waybill number ↔ our order.id.
        client_number = _esc((order_data.get("order_reference") or "")[:20])

        # SaveWaybillOffice uses typed XML elements (not Element Key/Value/Fields).
        # TypeOfPayer: 0 = заказчик; WayOfPayment: 1 = безнал.
        inner = (
            f"<m:Language/>"
            f"<m:Login>{login}</m:Login>"
            f"<m:Password>{pwd}</m:Password>"
            f"<m:Company/>"
            f"<m:Number/>"
            f"<m:ClientNumber>{client_number}</m:ClientNumber>"
            f"<m:OrderData>"
            f"<m:Recipient>"
            f"<m:Client>{_esc(r_client)}</m:Client>"
            + recipient_official_xml +
            f"<m:Address>"
            f"<m:Geography>{recipient_geo}</m:Geography>"
            f"<m:Info>{recipient_addr}</m:Info>"
            f"<m:FreeForm>true</m:FreeForm>"
            f"</m:Address>"
            f"<m:Phone>{_esc(recipient.get('phone', ''))}</m:Phone>"
            + _party_extras_xml(recipient) +
            urgency_xml +
            f"<m:Cargo>"
            f"<m:CargoDescription>{_esc(body_desc)}</m:CargoDescription>"
            f"<m:CargoPackageQty>{int(total_qty)}</m:CargoPackageQty>"
            f"<m:Weight>{round(float(total_weight), 3)}</m:Weight>"
            + vol_weight_xml +
            cargo_dims_xml +
            declared_xml +
            cod_xml +
            cargo_packages_xml +
            "</m:Cargo>"
            + recipient_pvz_xml +
            "</m:Recipient>"
            + reply_email_xml +
            reply_sms_xml +
            f"<m:Sender>"
            f"<m:Client>{_esc(s_client)}</m:Client>"
            + sender_official_xml +
            f"<m:Address>"
            f"<m:Geography>{sender_geo}</m:Geography>"
            f"<m:Info>{sender_addr}</m:Info>"
            f"<m:FreeForm>true</m:FreeForm>"
            f"</m:Address>"
            f"<m:Phone>{_esc(sender.get('phone', ''))}</m:Phone>"
            + _party_extras_xml(sender) +
            sender_pvz_xml +
            f"</m:Sender>"
            f"<m:TakeDate>{_esc(take_date)}</m:TakeDate>"
            f"<m:TypeOfCargo>{_esc(cargo_type_guid)}</m:TypeOfCargo>"
            f"<m:TypeOfPayer>{type_of_payer}</m:TypeOfPayer>"
            f"<m:WayOfPayment>{way_of_payment}</m:WayOfPayment>"
            + comment_xml +
            f"<m:DeliveryOfCargo>{_esc(cse_delivery)}</m:DeliveryOfCargo>"
            + parent_xml
            + additional_services_xml +
            "</m:OrderData>"
            "<m:Office/>"
        )
        resp_xml = httpx.post(
            self._url(creds),
            content=build_envelope("SaveWaybillOffice", inner),
            headers={"Content-Type": "text/xml; charset=utf-8"},
            timeout=_TIMEOUT,
        )
        if resp_xml.status_code >= 400:
            # Both request echo (our SOAP body with sender info) and CSE
            # response echo carry PII — run both through the scrubber before
            # they hit stderr / Sentry.
            body_snippet = mask_pii_text(resp_xml.text or "")[:2000]
            request_snippet = mask_pii_text(inner)[:1500]
            logger.error(
                "CSE SaveWaybillOffice HTTP %s at %s; request_inner_snippet=%s; response_body=%s",
                resp_xml.status_code, self._url(creds), request_snippet, body_snippet,
            )
            raise RuntimeError(
                f"CSE SaveWaybillOffice HTTP {resp_xml.status_code}: {body_snippet}"
            )

        # Response: <m:return><m:Items><m:Value>waybill_number</m:Value><m:Error>false</m:Error>...
        try:
            root = ET.fromstring(resp_xml.text)
        except ET.ParseError as exc:
            raise RuntimeError(f"CSE SaveWaybillOffice: invalid XML response: {exc}") from exc

        ns = _NM
        body = root.find(f"{{{_NS_SOAP}}}Body")
        if body is None:
            raise RuntimeError("CSE SaveWaybillOffice: no SOAP Body in response")

        fault = body.find(f"{{{_NS_SOAP}}}Fault")
        if fault is not None:
            msg = (fault.findtext("faultstring") or "").strip()
            raise RuntimeError(f"CSE SaveWaybillOffice SOAP Fault: {msg}")

        ret_el = None
        for resp_el in body:
            ret_el = resp_el.find(f"{ns}return")
            if ret_el is not None:
                break

        if ret_el is None:
            raise RuntimeError("CSE SaveWaybillOffice: no <return> in response")

        # Check top-level error. CSE SaveWaybillOffice uses <Error>/<ErrorInfo>
        # (not the Properties[Error=true] envelope used elsewhere). Description
        # may be embedded inside ErrorInfo — try to pull the numeric code out
        # if it's there, but always keep the full text as raw_info.
        top_error = ret_el.find(f"{ns}Error")
        if top_error is not None and (top_error.text or "").strip().lower() == "true":
            error_info = (ret_el.findtext(f"{ns}ErrorInfo") or "").strip()
            raise _parse_save_waybill_error(
                _extract_leading_code(error_info),
                error_info,
            )

        # Extract waybill number from Items/Value
        for items_el in ret_el.findall(f"{ns}Items"):
            item_error = items_el.find(f"{ns}Error")
            if item_error is not None and (item_error.text or "").strip().lower() == "true":
                error_info = (items_el.findtext(f"{ns}ErrorInfo") or "").strip()
                raise _parse_save_waybill_error(
                    _extract_leading_code(error_info),
                    error_info,
                )
            val_el = items_el.find(f"{ns}Value")
            if val_el is not None and (val_el.text or "").strip():
                return (val_el.text or "").strip()

        raise RuntimeError("CSE: SaveWaybillOffice returned no waybill number")

    # ── Service discovery ─────────────────────────────────────────────────────

    def get_available_services(
        self,
        creds: dict,
        from_city: str = "",
        to_city: str = "",
    ) -> list[CarrierServiceOption]:
        from app.modules.carriers.cse_geography import city_to_postcode_geo

        services: list[CarrierServiceOption] = [
            CarrierServiceOption(
                code="fragile",
                name="Хрупкий груз",
                available=True,
                note="Отмечается в описании вложения",
            ),
            # CSE Services reference GUIDs (used later when we migrate the dispatch
            # call to SaveDocuments/AdditionalServices):
            #   declared_value -> 6da21fe7-4f13-11dc-bda1-0015170f8c09
            #   insurance      -> cc03d9ad-61f4-11dc-bda1-0015170f8c09
            # Both are wired today via typed XML elements in SaveWaybillOffice:
            #   declared_value -> <m:DeclaredValueRate>
            #   insurance      -> <m:InsuranceRate>  (also requires declared value)
            CarrierServiceOption(
                code="declared_value",
                name="Объявленная стоимость",
                available=True,
                note="Задекларированная стоимость груза (лимит компенсации при потере)",
            ),
            CarrierServiceOption(
                code="insurance",
                name="Страхование",
                available=True,
                note="Требует указания объявленной стоимости; стоимость уточняется индивидуально",
            ),
            CarrierServiceOption(
                code="call_before_delivery",
                name="Звонок перед доставкой",
                available=True,
                note="Включено в тариф",
            ),
        ]

        cod_available = False
        card_available = False
        info_fetched = False

        if from_city and to_city:
            from_geo = city_to_postcode_geo(from_city)
            to_geo = city_to_postcode_geo(to_city)
            if from_geo and to_geo:
                try:
                    info = self.get_delivery_info(from_geo, to_geo, creds)
                    cod_available = bool(info.get("cod_available"))
                    card_available = bool(info.get("card_available"))
                    info_fetched = True
                except Exception as exc:
                    logger.debug("CSE get_delivery_info (non-fatal): %s", exc)

        note_suffix = "" if info_fetched else " (не удалось определить для маршрута)"
        services.append(CarrierServiceOption(
            code="cod",
            name="Наложенный платёж (COD)",
            available=cod_available,
            note=f"Доступность зависит от маршрута{note_suffix}",
        ))
        services.append(CarrierServiceOption(
            code="card_payment",
            name="Оплата картой при получении",
            available=card_available,
            note=f"Доступность зависит от маршрута{note_suffix}",
        ))
        return services

    # ── Report ───────────────────────────────────────────────────────────────

    # Public → CSE report-name mapping (per Web API docs «Report», page 235+).
    # Values are the exact "Report" parameter strings expected by CSE. Add a
    # new pair here to expose more reports without touching call sites.
    _REPORT_NAMES: dict[str, str] = {
        "invoices":           "ДетализацияСчетов",
        "partial_purchase":   "ЧастичныйВыкупТоваров",
        "customer_returns":   "ВозвратныеОтправленияКлиента",
        "cod_agent":          "ОтчетАгентаCOD",
        "stock_balances":     "ОстаткиТоваровНаСкладе",
        "discrepancies":      "РасхожденияЗаказовПоступлений",
    }

    def get_report(
        self,
        report_type: str,
        date_from: str,
        date_to: str,
        creds: dict,
        *,
        extra_params: dict[str, str] | None = None,
    ) -> list[dict]:
        """Fetch a CSE Report and return parsed rows.

        ``report_type``: public slug from ``_REPORT_NAMES`` (invoices,
        partial_purchase, customer_returns, cod_agent, stock_balances,
        discrepancies). Raises RuntimeError for unknown slugs BEFORE the API
        call — prevents typos from silently hitting the wire.

        ``date_from`` / ``date_to``: YYYY-MM-DD (client-side ISO). CSE expects
        dateTime — we normalise "YYYY-MM-DD" to "YYYY-MM-DDT00:00:00" so
        callers can pass just the date.

        ``extra_params``: optional pass-through for report-specific filters
        (e.g. Currency, ContractGUID). Values must be strings.

        Returns a list of dicts, one per row. Fields map from CSE ``<m:Fields>``
        Key/Value children; ValueType coercion follows the shared ``fields_of``
        helper (int / float / bool typed).
        """
        cse_name = self._REPORT_NAMES.get(report_type)
        if cse_name is None:
            raise RuntimeError(
                f"CSE get_report: unknown report_type {report_type!r}; "
                f"expected one of {sorted(self._REPORT_NAMES.keys())}"
            )

        def _iso(d: str) -> str:
            return d if "T" in d else f"{d}T00:00:00"

        extras: list[tuple[str, str, str]] = [
            ("Report", cse_name, "string"),
            ("DateFrom", _iso(date_from), "dateTime"),
            ("DateTo", _iso(date_to), "dateTime"),
        ]
        for k, v in (extra_params or {}).items():
            extras.append((k, str(v), "string"))

        inner = self._auth(creds) + _ref_params("Report", *extras)
        ret = self._post("Report", inner, creds, timeout=_TIMEOUT)

        rows: list[dict] = []
        for item in list_items(ret):
            row = fields_of(item)
            # Some reports emit row-level metadata via Properties (rare); flatten
            # them into the dict too so callers see everything in one place.
            for prop in props_of(item):
                key_el = prop.find(f"{_NM}Key")
                val_el = prop.find(f"{_NM}Value")
                if key_el is None or val_el is None:
                    continue
                key = (key_el.text or "").strip()
                if key and key not in row:
                    row[key] = (val_el.text or "").strip()
            if row:
                rows.append(row)
        return rows

    # ── CarrierAPIClient interface ───────────────────────────────────────────

    def create_invoice(self, order_data: dict, creds: dict) -> InvoiceResult:
        waybill_number = self.create_waybill(order_data, creds)
        logger.info(
            "CSE invoice created: waybill=%s order_id=%s",
            waybill_number, order_data.get("order_id"),
        )
        pdf_bytes: bytes | None = None
        # with_pdf=False — dispatch скачивает PDF отдельным шагом, когда номер
        # уже сохранён: печать (до нескольких запросов) не должна растягивать
        # вызов создания до таймаута бэкенда.
        if order_data.get("with_pdf", True):
            try:
                pdf_bytes = self.get_print_form(waybill_number, creds)
            except Exception as exc:
                logger.warning("CSE PDF fetch failed (non-fatal): %s", exc)
        return InvoiceResult(
            waybill_number=waybill_number,
            carrier_invoice_id=waybill_number,
            waybill_pdf_bytes=pdf_bytes,
        )

    def get_invoice_pdf(self, invoice_id: str, creds: dict) -> bytes:
        return self.get_print_form(invoice_id, creds)

    def find_invoice_by_reference(self, reference: str, creds: dict) -> str | None:
        # create_waybill передаёт ClientNumber = order_reference[:20].
        return self.find_waybill_by_client_number(reference[:20], creds)

    def cancel_invoice(self, invoice_id: str, creds: dict) -> bool:
        return self.delete_document(
            waybill_number=invoice_id,
            reason="Отмена клиентом",
            contact="Novex",
            phone=creds.get("contact_phone", "+70000000000"),
            creds=creds,
        )

    def test_connection(self, creds: dict) -> bool:
        """Test CSE connectivity and credentials.
        Step 1: Ping (no auth) — verifies network/endpoint.
        Step 2: GetReferenceData TypesOfCargo — verifies credentials.
        """
        try:
            ping_resp = httpx.post(
                self._url(creds),
                content=build_envelope("Ping", ""),
                headers={"Content-Type": "text/xml; charset=utf-8"},
                timeout=_TIMEOUT,
            )
            ping_ret = extract_return(ping_resp.text, "Ping")
            if (ping_ret.text or "").strip().lower() != "true":
                raise RuntimeError("CSE Ping returned non-true response")

            self._types_of_cargo(creds)
            return True
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(
                f"CSE HTTP {exc.response.status_code}: {exc}"
            ) from exc
        except Exception as exc:
            raise RuntimeError(f"CSE connection test failed: {exc}") from exc


# ---------------------------------------------------------------------------
# Internal helper used by both sync client and async tariff_engine
# ---------------------------------------------------------------------------

def _build_calc_inner(
    login: str,
    password: str,
    from_geo: str,
    to_geo: str,
    weight: float,
    qty: int,
    cargo_type_guid: str,
    volume_weight: float = 0.0,
    *,
    urgency_guid: str = "",
    delivery_of_cargo: str = "",
    declared_value: float = 0.0,
    insurance_rate: float = 0.0,
    additional_service_guids: list[str] | None = None,
    cod_amount: float = 0.0,
    cod_currency: str = "KZT",
) -> str:
    """Build the SOAP body for a CSE Calc request.

    volume_weight — volumetric weight in kg (CSE курьерская divisor = 5000, from
    ShippingMethods.DimensionalWeightFactor). Formula: sum((L·W·H(cm) / 5000) × qty).
    If > 0 we emit <VolumeWeight>; CSE bills by max(Weight, VolumeWeight).
    Omitting it underquotes bulky-light shipments.

    Optional (Phase 2 — recalc-after-services flow):
      urgency_guid            — scope the calc to a single tariff (else all 6).
      delivery_of_cargo       — CSE NameOfdeliverytype string ("ДоставкаДоДверей",
                                "Самовывоз", "СкладДверь", "СкладСклад").
      declared_value          — <DeclaredValueRate> amount.
      insurance_rate          — <InsuranceRate> amount (usually = declared_value).
      additional_service_guids — Services reference GUIDs to bill with the
                                shipment (Страхование, Объявленная стоимость, …).
                                Emitted via <Tables><Key>AdditionalServices</Key>.
      cod_amount / cod_currency — COD amount to be collected from recipient.
                                CSE bills an agent fee on top of the base
                                tariff which is included in the response
                                Total when we pass these fields.
    """
    vol_field = ""
    if volume_weight and volume_weight > 0:
        vol_field = (
            f"<m:Fields><m:Key>VolumeWeight</m:Key><m:Value>{volume_weight:.3f}</m:Value>"
            "<m:ValueType>float</m:ValueType></m:Fields>"
        )
    urgency_field = ""
    if urgency_guid:
        urgency_field = (
            f"<m:Fields><m:Key>Urgency</m:Key><m:Value>{_esc(urgency_guid)}</m:Value>"
            "<m:ValueType>string</m:ValueType></m:Fields>"
        )
    delivery_field = ""
    if delivery_of_cargo:
        delivery_field = (
            f"<m:Fields><m:Key>DeliveryType</m:Key><m:Value>{_esc(delivery_of_cargo)}</m:Value>"
            "<m:ValueType>string</m:ValueType></m:Fields>"
        )
    declared_field = ""
    if declared_value and declared_value > 0:
        declared_field = (
            f"<m:Fields><m:Key>DeclaredValueRate</m:Key><m:Value>{float(declared_value):.2f}</m:Value>"
            "<m:ValueType>float</m:ValueType></m:Fields>"
        )
    insurance_field = ""
    if insurance_rate and insurance_rate > 0:
        insurance_field = (
            f"<m:Fields><m:Key>InsuranceRate</m:Key><m:Value>{float(insurance_rate):.2f}</m:Value>"
            "<m:ValueType>float</m:ValueType></m:Fields>"
        )
    # ── COD fields ──────────────────────────────────────────────────────
    # AmountCOD signals CSE to fold the agent fee into the returned Total.
    # CurrencyCOD is the ISO 4217 → GUID mapping used elsewhere; keep
    # them in sync with the same table in `create_waybill`.
    cod_fields = ""
    if cod_amount and cod_amount > 0:
        _COD_CURRENCY_TO_GUID = {
            "KZT": "d3a2419e-e7e9-11e8-80c1-7cd30aec6901",
            "RUB": "ff3f7c38-4430-11dc-9497-0015170f8c09",
            "USD": "e6853795-4421-11dc-9497-0015170f8c09",
            "EUR": "e6853796-4421-11dc-9497-0015170f8c09",
        }
        currency_guid = _COD_CURRENCY_TO_GUID.get((cod_currency or "KZT").upper())
        if currency_guid:
            cod_fields = (
                f"<m:Fields><m:Key>AmountCOD</m:Key><m:Value>{float(cod_amount):.2f}</m:Value>"
                "<m:ValueType>float</m:ValueType></m:Fields>"
                f"<m:Fields><m:Key>CurrencyCOD</m:Key><m:Value>{currency_guid}</m:Value>"
                "<m:ValueType>string</m:ValueType></m:Fields>"
                "<m:Fields><m:Key>PaymentByRecipient</m:Key><m:Value>true</m:Value>"
                "<m:ValueType>boolean</m:ValueType></m:Fields>"
            )
    services_block = ""
    if additional_service_guids:
        items = "".join(
            f"<m:List><m:Key>Service</m:Key><m:Value>{_esc(g)}</m:Value>"
            "<m:ValueType>string</m:ValueType></m:List>"
            for g in additional_service_guids if g
        )
        if items:
            services_block = (
                "<m:Tables><m:Key>AdditionalServices</m:Key>"
                + items +
                "</m:Tables>"
            )
    return (
        f"<m:login>{_esc(login)}</m:login>"
        f"<m:password>{_esc(password)}</m:password>"
        "<m:data>"
        "<m:Key>Destinations</m:Key>"
        "<m:List>"
        "<m:Key>Destination</m:Key>"
        f"<m:Fields><m:Key>SenderGeography</m:Key><m:Value>{_esc(from_geo)}</m:Value>"
        "<m:ValueType>string</m:ValueType></m:Fields>"
        f"<m:Fields><m:Key>RecipientGeography</m:Key><m:Value>{_esc(to_geo)}</m:Value>"
        "<m:ValueType>string</m:ValueType></m:Fields>"
        f"<m:Fields><m:Key>TypeOfCargo</m:Key><m:Value>{_esc(cargo_type_guid)}</m:Value>"
        "<m:ValueType>string</m:ValueType></m:Fields>"
        f"<m:Fields><m:Key>Weight</m:Key><m:Value>{weight:.3f}</m:Value>"
        "<m:ValueType>float</m:ValueType></m:Fields>"
        + vol_field
        + urgency_field
        + delivery_field
        + declared_field
        + insurance_field
        + cod_fields +
        f"<m:Fields><m:Key>Qty</m:Key><m:Value>{qty}</m:Value>"
        "<m:ValueType>int</m:ValueType></m:Fields>"
        + services_block +
        "</m:List>"
        "</m:data>"
        "<m:parameters><m:Key>Parameters</m:Key></m:parameters>"
    )
