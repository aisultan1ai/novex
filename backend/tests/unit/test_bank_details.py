"""Bank transfer details shown to customers (БИК / КБе added 2026-10-08)."""
from __future__ import annotations

from decimal import Decimal

from app.modules.payments.providers.manual_bank_transfer import ManualBankTransferProvider

BASE = dict(
    recipient_name='ТОО "SMART LIFE SOLUTIONS"',
    bank_name='АО "Kaspi Bank"',
    iban="KZ63722S000048034660",
    bin_number="250640006388",
    knp="710",
)


def test_bik_and_kbe_reach_the_customer_payload():
    p = ManualBankTransferProvider(**BASE, bik="CASPKZKA", kbe="17")

    meta = p.initiate_payment(order_id=30, amount=Decimal("1680"), currency="KZT", description="x").metadata
    assert meta["bik"] == "CASPKZKA" and meta["kbe"] == "17"
    assert meta["knp"] == "710"
    assert meta["purpose"] == "Оплата доставки по заказу NOVEX-000030"
    assert p.get_bank_details()["bik"] == "CASPKZKA"


def test_old_settings_without_bik_kbe_still_work():
    """Existing deployments have no bik/kbe keys — the fields are optional."""
    p = ManualBankTransferProvider(**BASE)

    details = p.get_bank_details()
    assert details["bik"] == "" and details["kbe"] == ""
    assert details["iban"] == "KZ63722S000048034660"


def test_iban_is_valid_mod97():
    """Guards against a typo in the production IBAN (ISO 13616 checksum)."""
    iban = BASE["iban"]
    rearranged = iban[4:] + iban[:4]
    assert int("".join(str(int(c, 36)) for c in rearranged)) % 97 == 1
