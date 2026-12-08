"""Схемы «Несколько отправлений»: пакетный расчёт, создание пакета, ответы."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.modules.orders.schemas import ShipmentPackageInput, ShipmentPartyInput
from app.modules.quotes.schemas import RateQuoteItem

# Больше строк — уже не «пакет», а интеграция по API; и лимиты перевозчиков
# (Exline: 150 запросов/мин, блокировка до 3 часов при превышении).
MAX_BATCH_ROWS = 50

ShipmentType = Literal["parcel", "document"]
# Состояние пакета выводится из статусов его заказов (BatchesService.state).
BatchState = Literal[
    "awaiting_checkout", "awaiting_payment", "payment_under_review", "payment_rejected", "paid", "cancelled",
]
BatchMode = Literal["same_address", "different"]


def _norm_city(value: str) -> str:
    return value.strip()


# ── Пакетный расчёт ───────────────────────────────────────────────────────────


class BatchQuoteRow(BaseModel):
    to_city: str = Field(min_length=1, max_length=100)
    weight_kg: Decimal = Field(gt=0, le=1000)
    quantity: int = Field(gt=0, le=999)
    width_cm: Decimal = Field(default=Decimal("0"), ge=0, le=500)
    height_cm: Decimal = Field(default=Decimal("0"), ge=0, le=500)
    depth_cm: Decimal = Field(default=Decimal("0"), ge=0, le=500)

    _city = field_validator("to_city")(_norm_city)


class BatchQuoteRequest(BaseModel):
    from_city: str = Field(min_length=1, max_length=100)
    shipment_type: ShipmentType = "parcel"
    rows: list[BatchQuoteRow] = Field(min_length=1, max_length=MAX_BATCH_ROWS)

    _city = field_validator("from_city")(_norm_city)

    @model_validator(mode="after")
    def _parcel_dims(self) -> BatchQuoteRequest:
        # Как в одиночном расчёте: у посылки габариты обязательны (объёмный вес,
        # CSE требует Length/Width/Height), у документа — не используются.
        if self.shipment_type == "parcel":
            for i, r in enumerate(self.rows, start=1):
                if min(r.width_cm, r.height_cm, r.depth_cm) <= 0:
                    raise ValueError(f"Строка {i}: укажите габариты посылки")
        return self


class BatchQuoteRowResult(BaseModel):
    index: int
    quote_session_id: int | None = None
    public_token: str | None = None
    quotes: list[RateQuoteItem] = []
    # Перевозчики не дали ни одного тарифа (город не обслуживается и т.п.).
    error: str | None = None


class BatchQuoteResponse(BaseModel):
    rows: list[BatchQuoteRowResult]


# ── Создание пакета ───────────────────────────────────────────────────────────


class BatchOrderRow(BaseModel):
    quote_session_id: int = Field(gt=0)
    public_token: str = Field(min_length=1, max_length=64)
    rate_quote_id: int = Field(gt=0)
    recipient: ShipmentPartyInput
    package: ShipmentPackageInput


class BatchCreateRequest(BaseModel):
    mode: BatchMode = "different"
    sender: ShipmentPartyInput
    rows: list[BatchOrderRow] = Field(min_length=1, max_length=MAX_BATCH_ROWS)
    # Согласие отправителя/получателей на передачу персональных данных —
    # как в одиночном оформлении, но обязательно.
    pd_consent: bool = False

    @field_validator("pd_consent")
    @classmethod
    def _consent(cls, value: bool) -> bool:
        if not value:
            raise ValueError("Необходимо согласие на обработку персональных данных")
        return value


# ── Ответы ────────────────────────────────────────────────────────────────────


class BatchOrderItem(BaseModel):
    id: int
    status: str
    recipient_name: str | None
    to_city: str
    carrier_name: str
    tariff_name: str
    price: Decimal
    currency: str
    tracking_number: str | None = None
    dispatch_error: str | None = None


class BatchResponse(BaseModel):
    id: int
    mode: str
    shipment_type: str
    from_city: str
    orders_count: int
    total_amount: Decimal
    currency: str
    created_at: datetime
    payment_reference: str
    # Выводится из статусов заказов (BatchesService.state).
    state: BatchState
    # Сумма к оплате сейчас (заказы, ожидающие оплаты).
    amount_due: Decimal
    orders: list[BatchOrderItem] = []
    # Общий забор у перевозчика (T8.8): active / failed / skipped / cancelled.
    carrier_pickup_number: str | None = None
    carrier_pickup_status: str | None = None
    carrier_pickup_error: str | None = None


class BatchListItem(BaseModel):
    id: int
    orders_count: int
    total_amount: Decimal
    currency: str
    created_at: datetime
    state: BatchState


# ── Оплата пакета ─────────────────────────────────────────────────────────────


class BatchBankDetails(BaseModel):
    recipient_name: str
    bank_name: str
    iban: str
    bin: str
    knp: str
    bik: str = ""
    kbe: str = ""
    purpose: str


class BatchBankTransferResponse(BaseModel):
    payment_reference: str
    amount: Decimal
    currency: str
    orders_count: int
    bank_details: BatchBankDetails


class BatchPaymentResult(BaseModel):
    # Сколько заказов пакета затронуто (чек отправлен / оформлено по договору).
    orders: int
    message: str
