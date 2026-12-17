"""Клиент ticketing-service: участники и продажи по мероприятиям, GET /internal/events/stats."""

import logging
import uuid
from collections.abc import Sequence
from typing import Annotated

import httpx
from fastapi import Depends, Request
from pydantic import BaseModel, ValidationError
from tusumba_common import InternalClient

from app.schemas.events import Money

logger = logging.getLogger(__name__)

# Столько id Ticketing принимает в одном запросе, у секции с большим числом мероприятий - пачками.
BATCH_SIZE = 100


class TicketingUnavailable(Exception):
    """Ticketing не ответил или ответил ошибкой: статистика секции отдаётся частично."""


class EventSales(BaseModel):
    """Показатели мероприятия из Ticketing (OpenAPI Ticketing, EventStats)."""

    event_id: uuid.UUID
    participants: int
    tickets_sold: int
    revenue: Money


class EventSalesList(BaseModel):
    items: list[EventSales]


class TicketingClient:
    """ticketing = TicketingClient("http://ticketing:8000"); await ticketing.event_stats(ids)"""

    def __init__(self, base_url: str, *, client: httpx.AsyncClient | None = None) -> None:
        self._http = client or InternalClient(base_url=base_url)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def event_stats(self, event_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, EventSales]:
        stats: dict[uuid.UUID, EventSales] = {}
        for start in range(0, len(event_ids), BATCH_SIZE):
            batch = event_ids[start : start + BATCH_SIZE]
            for item in await self._fetch(batch):
                stats[item.event_id] = item
        return stats

    async def _fetch(self, event_ids: Sequence[uuid.UUID]) -> list[EventSales]:
        path = "/internal/events/stats"
        params = {"event_id": [str(event_id) for event_id in event_ids]}
        try:
            response = await self._http.get(path, params=params)
        except httpx.HTTPError:
            logger.warning("ticketing-service не ответил на %s", path, exc_info=True)
            raise TicketingUnavailable from None
        if response.status_code != 200:
            # 403 здесь значит неверный SERVICE_TOKEN: ошибка настройки, а не пользователя
            logger.error("ticketing-service ответил %s на %s", response.status_code, path)
            raise TicketingUnavailable
        try:
            return EventSalesList.model_validate_json(response.content).items
        except ValidationError:
            logger.error("ticketing-service вернул неожиданный ответ на %s", path)
            raise TicketingUnavailable from None


def get_ticketing_client(request: Request) -> TicketingClient:
    client: TicketingClient = request.app.state.ticketing_client
    return client


Ticketing = Annotated[TicketingClient, Depends(get_ticketing_client)]
