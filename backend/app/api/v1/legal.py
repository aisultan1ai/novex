"""Публичный эндпоинт для страниц Условий и Политики.

Фронтенд рендерит `/terms` и `/privacy`, беря отсюда текст с нужным языком.
Без авторизации, с коротким Cache-Control (документы меняются редко, но после
изменения в админке новая версия должна подхватиться быстро).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.i18n import current_locale
from app.modules.legal.models import LEGAL_SLUGS
from app.modules.legal.repository import LegalDocumentRepository

router = APIRouter(prefix="/legal", tags=["legal"])
_repo = LegalDocumentRepository()


class PublicLegalDocument(BaseModel):
    slug: str
    title: str
    body: str
    updated_at: str


@router.get("/{slug}", response_model=PublicLegalDocument, summary="Юр. документ")
def get_public_document(
    slug: str,
    response: Response,
    db: Session = Depends(get_db),
) -> PublicLegalDocument:
    if slug not in LEGAL_SLUGS:
        raise HTTPException(status_code=404, detail="Документ не найден")
    row = _repo.get(db, slug)
    if row is None:
        raise HTTPException(status_code=404, detail="Документ не найден")
    loc = current_locale()
    title = row.title_kk if loc == "kk" else row.title_ru
    body = row.body_kk if loc == "kk" else row.body_ru
    # Браузер может держать ответ 60 сек; при изменении из админки новая
    # редакция всё равно появится в течение минуты. Большого трафика на этих
    # страницах нет, кэширование — больше про корректность, чем про нагрузку.
    response.headers["Cache-Control"] = "public, max-age=60"
    return PublicLegalDocument(
        slug=row.slug,
        title=title,
        body=body,
        updated_at=row.updated_at.isoformat() if row.updated_at else "",
    )
