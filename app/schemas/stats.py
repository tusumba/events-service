"""Статистика секции (OpenAPI Events: ClubStats, ClubEventStats)."""

import datetime as dt
import uuid
from typing import ClassVar

from app.schemas.events import Money, OmitEmptyModel


class ClubEventStats(OmitEmptyModel):
    """Показатели мероприятия секции; продаж нет у бесплатного и без ответа Ticketing."""

    omit_if_none: ClassVar[tuple[str, ...]] = ("tickets_sold", "revenue")

    event_id: uuid.UUID
    title: str
    date: dt.date
    is_free: bool
    # null - Ticketing не ответил, клиент показывает сообщение о проблеме (partial = true).
    participants: int | None
    tickets_sold: int | None = None
    revenue: Money | None = None


class ClubStats(OmitEmptyModel):
    """Сводка по мероприятиям секции; итогов продаж нет, если у секции нет платных мероприятий."""

    omit_if_none: ClassVar[tuple[str, ...]] = ("tickets_sold_total", "revenue_total")

    club_id: uuid.UUID
    events_total: int
    participants_total: int | None
    tickets_sold_total: int | None = None
    revenue_total: Money | None = None
    partial: bool
    events: list[ClubEventStats]
    updated_at: dt.datetime
