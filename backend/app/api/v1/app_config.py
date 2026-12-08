"""Настройки мобильного приложения (задача B4, ТЗ приложения 5.13).

Приложение запрашивает их при запуске и при возврате из фона:
  • min_version — ниже этой версии приложение показывает экран «Обновите
    приложение» и не пускает дальше (например, после несовместимого изменения API);
  • store_url — куда ведёт кнопка «Обновить»;
  • support — контакты поддержки в профиле (меняются без релиза приложения).

Значения берутся из platform_settings (ключи app.*, редактирует админ в
/admin/settings) и падают обратно на переменные окружения.
Без авторизации: экран обновления должен работать и до входа.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db
from app.modules.platform_settings.repository import PlatformSettingsRepository

router = APIRouter(prefix="/app", tags=["app"])
_repo = PlatformSettingsRepository()

# Ключ platform_settings → поле настроек окружения (значение по умолчанию).
APP_SETTING_KEYS: dict[str, str] = {
    "app.min_version_ios": "app_min_version_ios",
    "app.min_version_android": "app_min_version_android",
    "app.store_url_ios": "app_store_url_ios",
    "app.store_url_android": "app_store_url_android",
    "app.support_phone": "support_phone",
    "app.support_email": "support_email",
    "app.support_whatsapp": "support_whatsapp",
}


class PlatformValues(BaseModel):
    ios: str
    android: str


class SupportContacts(BaseModel):
    phone: str
    email: str
    whatsapp: str


class AppConfigResponse(BaseModel):
    min_version: PlatformValues
    store_url: PlatformValues
    support: SupportContacts


def load_app_values(db: Session) -> dict[str, str]:
    settings = get_settings()
    # Пустое значение в админке = «как в окружении».
    return {
        key: _repo.get(db, key, default="").strip() or str(getattr(settings, field)).strip()
        for key, field in APP_SETTING_KEYS.items()
    }


@router.get("/config", response_model=AppConfigResponse, summary="Настройки мобильного приложения")
def get_app_config(response: Response, db: Session = Depends(get_db)) -> AppConfigResponse:
    v = load_app_values(db)
    # Короткий кэш: после поднятия min_version приложения узнают об этом быстро.
    response.headers["Cache-Control"] = "public, max-age=300"
    return AppConfigResponse(
        min_version=PlatformValues(ios=v["app.min_version_ios"], android=v["app.min_version_android"]),
        store_url=PlatformValues(ios=v["app.store_url_ios"], android=v["app.store_url_android"]),
        support=SupportContacts(
            phone=v["app.support_phone"], email=v["app.support_email"], whatsapp=v["app.support_whatsapp"],
        ),
    )
