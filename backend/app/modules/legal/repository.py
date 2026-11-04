from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.legal.models import LegalDocument


class LegalDocumentRepository:
    def get(self, db: Session, slug: str) -> LegalDocument | None:
        return db.scalar(select(LegalDocument).where(LegalDocument.slug == slug))

    def list_all(self, db: Session) -> list[LegalDocument]:
        return list(db.scalars(select(LegalDocument).order_by(LegalDocument.slug)).all())

    def update(
        self,
        db: Session,
        slug: str,
        *,
        title_ru: str,
        title_kk: str,
        body_ru: str,
        body_kk: str,
        updated_by_user_id: int | None,
    ) -> LegalDocument:
        row = self.get(db, slug)
        if row is None:
            # Админ редактирует существующие строки — создавать новые slug'и
            # через API нельзя (список фиксирован в LEGAL_SLUGS). Сюда попадаем,
            # только если миграция не отработала; создадим строку, чтобы
            # редактор не падал.
            row = LegalDocument(slug=slug)
            db.add(row)
        row.title_ru = title_ru
        row.title_kk = title_kk
        row.body_ru = body_ru
        row.body_kk = body_kk
        row.updated_by_user_id = updated_by_user_id
        db.flush()
        return row
