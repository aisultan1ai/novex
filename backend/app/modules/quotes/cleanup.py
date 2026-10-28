"""Удаление устаревших расчётов (quote_sessions + rate_quotes).

Внешние ключи rate_quotes → quote_sessions и order_drafts → quote_sessions /
rate_quotes объявлены без ON DELETE, а ORM-каскад модели не срабатывает при
SQL-запросе DELETE. Поэтому удаляем вручную: сначала тарифы, затем сессии, и
только те сессии, на которые не ссылается ни один заказ — заказ должен
открываться и после истечения расчёта.
"""

from __future__ import annotations

import logging

from sqlalchemy import ColumnElement, and_, delete, exists, select
from sqlalchemy.orm import Session

from app.modules.orders.models import OrderDraft
from app.modules.quotes.models import QuoteSession, RateQuote

logger = logging.getLogger(__name__)

_BATCH_SIZE = 1000
# Не больше 50 000 сессий за запуск: задача держит Redis-блокировку
# ограниченное время, остаток уйдёт в следующий запуск.
_MAX_BATCHES = 50


def purge_quote_sessions(db: Session, *conditions: ColumnElement[bool]) -> int:
    """Удалить сессии, подходящие под ``conditions``, вместе с их тарифами.

    Сессии, связанные с заказом (через quote_session_id или выбранный тариф),
    пропускаются. Каждая пачка коммитится отдельно, чтобы не держать
    длинную транзакцию. Возвращает число удалённых сессий.
    """
    has_order = exists().where(OrderDraft.quote_session_id == QuoteSession.id)
    # Подстраховка: выбранный тариф заказа всегда из его же сессии, но если
    # когда-нибудь это не так — такую сессию тоже не трогаем.
    has_selected_rate = exists().where(
        and_(
            RateQuote.quote_session_id == QuoteSession.id,
            OrderDraft.selected_rate_quote_id == RateQuote.id,
        )
    )

    total = 0
    for _ in range(_MAX_BATCHES):
        ids = db.scalars(
            select(QuoteSession.id)
            .where(*conditions, ~has_order, ~has_selected_rate)
            .order_by(QuoteSession.id)
            .limit(_BATCH_SIZE)
        ).all()
        if not ids:
            break
        db.execute(delete(RateQuote).where(RateQuote.quote_session_id.in_(ids)))
        db.execute(delete(QuoteSession).where(QuoteSession.id.in_(ids)))
        db.commit()
        total += len(ids)
        if len(ids) < _BATCH_SIZE:
            break
    return total
