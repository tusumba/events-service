"""Статистика секции для её администратора (#18105): участники и продажи по мероприятиям.

Мероприятия секции хранятся здесь, участников и продажи считает Ticketing
(GET /internal/events/stats). Если Ticketing не ответил, отдаётся то, что известно Events,
с partial = true: клиент показывает доступную статистику и сообщение о проблеме.
"""

import datetime as dt
import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from tusumba_common import ApiError

from app.clients.ticketing import EventSales, TicketingClient, TicketingUnavailable
from app.models import Club, ClubStatus, Event, EventVersion, LifecycleStatus
from app.repositories.clubs import is_club_admin
from app.schemas.events import Money
from app.schemas.stats import ClubEventStats, ClubStats
from app.services.clubs import club_not_found

FORBIDDEN = (403, "forbidden", "У вас нет прав на просмотр статистики секции.")
UNAVAILABLE = (503, "service_unavailable", "Статистика секции временно недоступна.")


async def club_stats(
    session: AsyncSession, ticketing: TicketingClient, club_id: uuid.UUID, user_id: uuid.UUID
) -> ClubStats:
    try:
        published = await session.scalar(
            select(Club.id).where(Club.id == club_id, Club.status == ClubStatus.PUBLISHED)
        )
        if published is None:
            raise club_not_found()
        if not await is_club_admin(session, club_id, user_id):
            raise ApiError(*FORBIDDEN)
        rows = (
            await session.execute(
                select(Event.id, EventVersion.title, Event.date, Event.is_free)
                .join(EventVersion, EventVersion.id == Event.current_version_id)
                .where(Event.club_id == club_id, Event.lifecycle_status == LifecycleStatus.ACTIVE)
                .order_by(Event.date.desc(), Event.id)
            )
        ).all()
    except (SQLAlchemyError, OSError) as exc:
        raise ApiError(*UNAVAILABLE) from exc

    sales: dict[uuid.UUID, EventSales] = {}
    if rows:
        try:
            sales = await ticketing.event_stats([row.id for row in rows])
        except TicketingUnavailable:
            sales = {}
    events = [
        _event_stats(row.id, row.title, row.date, row.is_free, sales.get(row.id)) for row in rows
    ]
    paid = [event for event in events if not event.is_free]
    revenue = _total([event.revenue.amount if event.revenue else None for event in paid])
    return ClubStats(
        club_id=club_id,
        events_total=len(events),
        participants_total=_total([event.participants for event in events]),
        tickets_sold_total=_total([event.tickets_sold for event in paid]) if paid else None,
        revenue_total=Money(amount=revenue) if paid and revenue is not None else None,
        partial=any(event.participants is None for event in events),
        events=events,
        updated_at=dt.datetime.now(dt.UTC),
    )


def _event_stats(
    event_id: uuid.UUID, title: str, date: dt.date, is_free: bool, sales: EventSales | None
) -> ClubEventStats:
    stats = ClubEventStats(
        event_id=event_id,
        title=title,
        date=date,
        is_free=is_free,
        participants=sales.participants if sales else None,
    )
    if sales and not is_free:
        stats.tickets_sold = sales.tickets_sold
        stats.revenue = sales.revenue
    return stats


def _total(values: Sequence[int | None]) -> int | None:
    """Сумма показателя; None, если хотя бы по одному мероприятию данных нет."""
    if any(value is None for value in values):
        return None
    return sum(value for value in values if value is not None)
