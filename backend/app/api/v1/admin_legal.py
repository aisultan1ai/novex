"""Админ-эндпоинты редактирования юр. страниц (Условия, Политика).

Список slug'ов фиксирован (`terms`, `privacy`): строки создаются миграцией,
админ только правит тексты.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.dependencies import require_admin
from app.modules.audit.service import AuditService
from app.modules.identity.models import User
from app.modules.legal.models import LEGAL_SLUGS, LegalDocument
from app.modules.legal.repository import LegalDocumentRepository

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin/legal", tags=["admin:legal"])
_repo = LegalDocumentRepository()
_audit_svc = AuditService()


class LegalDocumentOut(BaseModel):
    slug: str
    title_ru: str
    title_kk: str
    body_ru: str
    body_kk: str
    updated_at: str

    @classmethod
    def from_model(cls, row: LegalDocument) -> "LegalDocumentOut":
        return cls(
            slug=row.slug,
            title_ru=row.title_ru,
            title_kk=row.title_kk,
            body_ru=row.body_ru,
            body_kk=row.body_kk,
            updated_at=row.updated_at.isoformat() if row.updated_at else "",
        )


class LegalDocumentUpdate(BaseModel):
    title_ru: str = Field(min_length=1, max_length=200)
    title_kk: str = Field(min_length=1, max_length=200)
    # Тело не ограничиваем верхней длиной жёстко: полноценные условия и
    # политика легко уходят за 10-20 КБ. PostgreSQL TEXT не имеет лимита.
    body_ru: str = Field(min_length=1)
    body_kk: str = Field(min_length=1)


def _ensure_known_slug(slug: str) -> None:
    if slug not in LEGAL_SLUGS:
        raise HTTPException(status_code=404, detail="Документ не найден")


@router.get("", response_model=list[LegalDocumentOut], summary="Список юр. документов")
def list_documents(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> list[LegalDocumentOut]:
    return [LegalDocumentOut.from_model(r) for r in _repo.list_all(db)]


@router.get("/{slug}", response_model=LegalDocumentOut, summary="Документ по slug")
def get_document(
    slug: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> LegalDocumentOut:
    _ensure_known_slug(slug)
    row = _repo.get(db, slug)
    if row is None:
        raise HTTPException(status_code=404, detail="Документ не найден")
    return LegalDocumentOut.from_model(row)


@router.put("/{slug}", response_model=LegalDocumentOut, summary="Обновить документ")
def update_document(
    slug: str,
    payload: LegalDocumentUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> LegalDocumentOut:
    _ensure_known_slug(slug)
    row = _repo.update(
        db,
        slug,
        title_ru=payload.title_ru.strip(),
        title_kk=payload.title_kk.strip(),
        body_ru=payload.body_ru,
        body_kk=payload.body_kk,
        updated_by_user_id=admin.id,
    )
    db.commit()
    _audit_svc.log(
        db,
        actor=admin,
        action="legal.update",
        resource_type="legal_document",
        new_value={"slug": slug},
    )
    db.commit()
    db.refresh(row)
    logger.info("Legal document %s updated by user_id=%s", slug, admin.id)
    return LegalDocumentOut.from_model(row)
