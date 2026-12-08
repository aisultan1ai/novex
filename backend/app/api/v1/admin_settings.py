from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.v1.app_config import APP_SETTING_KEYS
from app.core.config import get_settings as get_app_settings
from app.core.db import get_db
from app.core.dependencies import require_admin, require_admin_or_operator
from app.modules.audit.service import AuditService
from app.modules.identity.models import User
from app.modules.platform_settings.repository import PlatformSettingsRepository

router = APIRouter(prefix="/admin/settings", tags=["admin:settings"])
_repo = PlatformSettingsRepository()
_audit_svc = AuditService()

COMMISSION_RATE_KEY = "commission_rate"
BANK_KEYS = [
    "bank_recipient_name",
    "bank_name",
    "bank_iban",
    "bank_bin",
    "bank_knp",
    "bank_bik",
    "bank_kbe",
]


class BankTransferSettings(BaseModel):
    recipient_name: str = ""
    bank_name: str = ""
    iban: str = ""
    bin: str = ""
    knp: str = ""
    # Optional: companies paying by платёжное поручение need the bank's БИК and
    # the beneficiary's КБе (17 for a ТОО); individuals in a bank app usually do not.
    bik: str = ""
    kbe: str = ""


class MobileAppSettings(BaseModel):
    """Мобильное приложение: GET /app/config. Пустое поле → значение по умолчанию
    из окружения сервера (см. mobile_app_defaults в ответе)."""

    min_version_ios: str = ""
    min_version_android: str = ""
    store_url_ios: str = ""
    store_url_android: str = ""
    support_phone: str = ""
    support_email: str = ""
    support_whatsapp: str = ""


class PlatformSettingsResponse(BaseModel):
    commission_rate: str
    bank_transfer: BankTransferSettings
    # То, что сохранил админ (пустое = не задано)…
    mobile_app: MobileAppSettings
    # …и что получит приложение вместо пустого поля (переменные окружения).
    mobile_app_defaults: MobileAppSettings


class PlatformSettingsUpdate(BaseModel):
    commission_rate: str | None = None
    bank_transfer: BankTransferSettings | None = None
    mobile_app: MobileAppSettings | None = None


_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_RE = re.compile(r"^\+?[\d\s()-]+$")

_MOBILE_FIELD_LABELS = {
    "min_version_ios": "Минимальная версия iOS",
    "min_version_android": "Минимальная версия Android",
    "store_url_ios": "Ссылка на App Store",
    "store_url_android": "Ссылка на Google Play",
    "support_phone": "Телефон поддержки",
    "support_email": "Email поддержки",
    "support_whatsapp": "WhatsApp поддержки",
}


def _mobile_app_error(values: dict[str, str]) -> str | None:
    """Первая ошибка в настройках приложения или None. Пустые поля допустимы."""

    def digits(value: str) -> int:
        return sum(ch.isdigit() for ch in value)

    checks = {
        "min_version_ios": lambda v: _VERSION_RE.match(v) is not None,
        "min_version_android": lambda v: _VERSION_RE.match(v) is not None,
        "store_url_ios": lambda v: v.startswith("https://") and len(v) > len("https://"),
        "store_url_android": lambda v: v.startswith("https://") and len(v) > len("https://"),
        "support_phone": lambda v: _PHONE_RE.match(v) is not None and 10 <= digits(v) <= 15,
        "support_email": lambda v: _EMAIL_RE.match(v) is not None,
        # wa.me принимает только цифры номера в международном формате.
        "support_whatsapp": lambda v: _PHONE_RE.match(v) is not None and 10 <= digits(v) <= 15,
    }
    hints = {
        "min_version_ios": "формат 1.2.3",
        "min_version_android": "формат 1.2.3",
        "store_url_ios": "ссылка должна начинаться с https://",
        "store_url_android": "ссылка должна начинаться с https://",
        "support_phone": "номер в формате +7 700 000 00 00",
        "support_email": "некорректный email",
        "support_whatsapp": "номер в формате +7 700 000 00 00",
    }
    for field, ok in checks.items():
        value = values[field]
        if value and not ok(value):
            return f"{_MOBILE_FIELD_LABELS[field]}: {hints[field]}"
    return None


def _load_mobile_app(db: Session) -> MobileAppSettings:
    return MobileAppSettings(
        **{key.removeprefix("app."): _repo.get(db, key, default="").strip() for key in APP_SETTING_KEYS}
    )


def _mobile_app_defaults() -> MobileAppSettings:
    settings = get_app_settings()
    return MobileAppSettings(
        **{
            key.removeprefix("app."): str(getattr(settings, field)).strip()
            for key, field in APP_SETTING_KEYS.items()
        }
    )


def _response(db: Session) -> PlatformSettingsResponse:
    return PlatformSettingsResponse(
        commission_rate=_repo.get(db, COMMISSION_RATE_KEY, default="0.00"),
        bank_transfer=_load_bank(db),
        mobile_app=_load_mobile_app(db),
        mobile_app_defaults=_mobile_app_defaults(),
    )


def _load_bank(db: Session) -> BankTransferSettings:
    return BankTransferSettings(
        recipient_name=_repo.get(db, "bank_recipient_name", default="ТОО Novex"),
        bank_name=_repo.get(db, "bank_name", default="Halyk Bank"),
        iban=_repo.get(db, "bank_iban", default=""),
        bin=_repo.get(db, "bank_bin", default=""),
        knp=_repo.get(db, "bank_knp", default="710"),
        bik=_repo.get(db, "bank_bik", default=""),
        kbe=_repo.get(db, "bank_kbe", default=""),
    )


@router.get("", response_model=PlatformSettingsResponse, summary="Настройки платформы")
def get_settings(
    db: Session = Depends(get_db),
    _=Depends(require_admin_or_operator),
) -> PlatformSettingsResponse:
    return _response(db)


@router.patch("", response_model=PlatformSettingsResponse, summary="Обновить настройки")
def update_settings(
    payload: PlatformSettingsUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> PlatformSettingsResponse:
    # Сначала проверка, потом запись: ошибка не должна оставлять полсохранения.
    app_values: dict[str, str] | None = None
    if payload.mobile_app is not None:
        app_values = {k: str(v).strip() for k, v in payload.mobile_app.model_dump().items()}
        error = _mobile_app_error(app_values)
        if error:
            raise HTTPException(status_code=422, detail=error)

    if payload.commission_rate is not None:
        try:
            rate = Decimal(payload.commission_rate)
        except InvalidOperation as err:
            raise HTTPException(status_code=422, detail="commission_rate должен быть числом") from err
        if not (Decimal("0") <= rate <= Decimal("1")):
            raise HTTPException(status_code=422, detail="commission_rate должен быть от 0 до 1")
        _repo.set(db, COMMISSION_RATE_KEY, str(rate.quantize(Decimal("0.0001"))))

    if payload.bank_transfer is not None:
        bt = payload.bank_transfer
        _repo.set(db, "bank_recipient_name", bt.recipient_name.strip())
        _repo.set(db, "bank_name", bt.bank_name.strip())
        _repo.set(db, "bank_iban", bt.iban.strip())
        _repo.set(db, "bank_bin", bt.bin.strip())
        _repo.set(db, "bank_knp", bt.knp.strip())
        _repo.set(db, "bank_bik", bt.bik.strip().upper())
        _repo.set(db, "bank_kbe", bt.kbe.strip())

    if app_values is not None:
        for key in APP_SETTING_KEYS:
            _repo.set(db, key, app_values[key.removeprefix("app.")])

    db.commit()
    _audit_svc.log(
        db,
        actor=admin,
        action="settings.update",
        resource_type="settings",
        new_value=payload.model_dump(exclude_none=True),
    )
    db.commit()
    return _response(db)
