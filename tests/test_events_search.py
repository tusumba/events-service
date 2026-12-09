import datetime as dt
from collections.abc import AsyncIterator
from decimal import Decimal

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import EventStatus
from app.services.events import today_in_novosibirsk
from tests.events_factory import TODAY, add_event, add_version
from tests.test_events_filters import titles


@pytest.fixture
async def api(app: FastAPI, client: httpx2.AsyncClient) -> AsyncIterator[httpx2.AsyncClient]:
    app.dependency_overrides[today_in_novosibirsk] = lambda: TODAY
    yield client


async def test_search_by_title(api: httpx2.AsyncClient, session: AsyncSession) -> None:
    await add_event(session, title="Осенний фестиваль", date=TODAY)
    await add_event(session, title="Лекция", date=TODAY + dt.timedelta(days=1))

    assert await titles(api, query="фестиваль") == ["Осенний фестиваль"]
    assert await titles(api, query="  ФЕСТИВ ") == ["Осенний фестиваль"]
    assert await titles(api, query="балет") == []
    assert await titles(api, query="") == await titles(api)
    assert await titles(api, query="   ") == await titles(api)


async def test_search_uses_current_title(api: httpx2.AsyncClient, session: AsyncSession) -> None:
    event = await add_event(session, title="Старое название")
    await add_version(session, event, "Новое название")
    await add_event(session, title="Новое скрытое", deleted=True)

    assert await titles(api, query="старое") == []
    assert await titles(api, query="новое") == ["Новое название"]


async def test_search_wildcards_are_literal(
    api: httpx2.AsyncClient, session: AsyncSession
) -> None:
    await add_event(session, title="100%")
    await add_event(session, title="А_Б")
    await add_event(session, title="Обычное")

    assert await titles(api, query="%") == ["100%"]
    assert await titles(api, query="_") == ["А_Б"]


async def test_search_with_filters_and_pagination(
    api: httpx2.AsyncClient, session: AsyncSession
) -> None:
    for day in range(3):
        await add_event(
            session,
            title=f"Фестиваль {day}",
            date=TODAY + dt.timedelta(days=day),
            price=Decimal("100"),
        )
    await add_event(session, title="Фестиваль бесплатный")
    await add_event(
        session, title="Фестиваль в Бердске", price=Decimal("100"), place_address="Бердск"
    )
    await add_event(
        session, title="Фестиваль отменён", price=Decimal("100"), status=EventStatus.NOT_HELD
    )
    await add_event(session, title="Лекция", price=Decimal("100"))

    response = await api.get(
        "/v1/events",
        params={
            "query": "фестиваль",
            "is_free": "false",
            "place": "Пирогова",
            "status": "confirmed",
            "date_to": str(TODAY + dt.timedelta(days=1)),
            "page": 2,
            "size": 1,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert [item["title"] for item in body["items"]] == ["Фестиваль 1"]
    assert (body["total"], body["page"], body["size"]) == (2, 2, 1)


async def test_title_search_can_use_trigram_index(session: AsyncSession) -> None:
    await session.execute(text("SET LOCAL enable_seqscan = off"))
    plan = await session.execute(
        text("EXPLAIN SELECT id FROM events.event_versions WHERE title ILIKE '%фестиваль%'")
    )
    assert "ix_event_versions_title_trgm" in "\n".join(row[0] for row in plan)
