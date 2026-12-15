"""GET /v1/clubs/{id}/stats: участники и продажи по мероприятиям секции (#18105, #19707)."""

import datetime as dt
import uuid
from collections.abc import Sequence
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession
from tusumba_common.testing import generate_keypair, make_token

from app.clients.ticketing import EventSales, TicketingUnavailable, get_ticketing_client
from app.models import ClubStatus
from app.schemas.events import Money
from tests.clubs_factory import add_club
from tests.events_factory import TODAY, add_event, add_version


class FakeTicketing:
    """Ticketing с заданными показателями; unavailable - не отвечает."""

    def __init__(self) -> None:
        self.stats: dict[uuid.UUID, EventSales] = {}
        self.unavailable = False
        self.requests: list[list[uuid.UUID]] = []

    def set(self, event_id: uuid.UUID, participants: int, tickets_sold: int, amount: int) -> None:
        self.stats[event_id] = EventSales(
            event_id=event_id,
            participants=participants,
            tickets_sold=tickets_sold,
            revenue=Money(amount=amount),
        )

    async def event_stats(self, event_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, EventSales]:
        self.requests.append(list(event_ids))
        if self.unavailable:
            raise TicketingUnavailable
        empty = {"participants": 0, "tickets_sold": 0, "revenue": Money(amount=0)}
        return {
            event_id: self.stats.get(event_id) or EventSales(event_id=event_id, **empty)
            for event_id in event_ids
        }


@pytest.fixture
def ticketing(app: FastAPI) -> FakeTicketing:
    fake = FakeTicketing()
    app.dependency_overrides[get_ticketing_client] = lambda: fake
    return fake


@pytest.fixture
def private_key(monkeypatch: pytest.MonkeyPatch) -> str:
    private, public = generate_keypair()
    monkeypatch.setenv("JWT_PUBLIC_KEY", public)
    return private


@pytest.fixture
def admin() -> uuid.UUID:
    return uuid.uuid4()


def bearer(private_key: str, user_id: uuid.UUID) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_token(private_key, user_id=str(user_id))}"}


async def get_stats(
    client: httpx2.AsyncClient, club_id: uuid.UUID | str, private_key: str, user_id: uuid.UUID
) -> httpx2.Response:
    return await client.get(f"/v1/clubs/{club_id}/stats", headers=bearer(private_key, user_id))


def without_time(body: dict[str, Any]) -> dict[str, Any]:
    updated_at = dt.datetime.fromisoformat(body.pop("updated_at"))
    assert abs(dt.datetime.now(dt.UTC) - updated_at) < dt.timedelta(minutes=1)
    return body


async def test_admin_sees_participants_and_sales_of_paid_and_free_events(
    client: httpx2.AsyncClient,
    session: AsyncSession,
    ticketing: FakeTicketing,
    private_key: str,
    admin: uuid.UUID,
) -> None:
    club = await add_club(session, "Шахматы", admins=(admin,))
    tournament = await add_event(
        session, title="Турнир", date=TODAY, price=Decimal(500), club_id=club.id
    )
    await add_version(session, tournament, "Турнир по блицу")
    training = await add_event(
        session, title="Тренировка", date=TODAY - dt.timedelta(days=7), club_id=club.id
    )
    await add_event(session, title="Удалённое", club_id=club.id, deleted=True)
    await add_event(session, title="Чужая секция", club_id=(await add_club(session, "Го")).id)
    await add_event(session, title="Без секции")
    # Контрольные данные: 2 билета по 500 (#18101) и трое записавшихся на бесплатное.
    ticketing.set(tournament.id, participants=2, tickets_sold=2, amount=100000)
    ticketing.set(training.id, participants=3, tickets_sold=0, amount=0)

    response = await get_stats(client, club.id, private_key, admin)

    assert response.status_code == 200, response.text
    assert ticketing.requests == [[tournament.id, training.id]]
    assert without_time(response.json()) == {
        "club_id": str(club.id),
        "events_total": 2,
        "participants_total": 5,
        "tickets_sold_total": 2,
        "revenue_total": {"amount": 100000, "currency": "RUB"},
        "partial": False,
        "events": [
            {
                "event_id": str(tournament.id),
                "title": "Турнир по блицу",
                "date": TODAY.isoformat(),
                "is_free": False,
                "participants": 2,
                "tickets_sold": 2,
                "revenue": {"amount": 100000, "currency": "RUB"},
            },
            {
                "event_id": str(training.id),
                "title": "Тренировка",
                "date": (TODAY - dt.timedelta(days=7)).isoformat(),
                "is_free": True,
                "participants": 3,
            },
        ],
    }


async def test_only_free_events_have_no_sales(
    client: httpx2.AsyncClient,
    session: AsyncSession,
    ticketing: FakeTicketing,
    private_key: str,
    admin: uuid.UUID,
) -> None:
    club = await add_club(session, "Шахматы", admins=(admin,))
    lecture = await add_event(session, club_id=club.id)
    ticketing.set(lecture.id, participants=4, tickets_sold=0, amount=0)

    body = (await get_stats(client, club.id, private_key, admin)).json()

    assert (body["events_total"], body["participants_total"], body["partial"]) == (1, 4, False)
    assert "tickets_sold_total" not in body
    assert "revenue_total" not in body
    assert body["events"][0]["participants"] == 4
    assert "tickets_sold" not in body["events"][0]


async def test_paid_event_without_sales_has_zero_sales(
    client: httpx2.AsyncClient,
    session: AsyncSession,
    ticketing: FakeTicketing,
    private_key: str,
    admin: uuid.UUID,
) -> None:
    club = await add_club(session, "Шахматы", admins=(admin,))
    await add_event(session, price=Decimal(300), club_id=club.id)

    body = (await get_stats(client, club.id, private_key, admin)).json()

    assert body["tickets_sold_total"] == 0
    assert body["revenue_total"] == {"amount": 0, "currency": "RUB"}
    assert body["events"][0]["tickets_sold"] == 0
    assert body["events"][0]["revenue"] == {"amount": 0, "currency": "RUB"}


async def test_club_without_events(
    client: httpx2.AsyncClient,
    session: AsyncSession,
    ticketing: FakeTicketing,
    private_key: str,
    admin: uuid.UUID,
) -> None:
    club = await add_club(session, "Шахматы", admins=(admin,))

    response = await get_stats(client, club.id, private_key, admin)

    assert response.status_code == 200, response.text
    assert without_time(response.json()) == {
        "club_id": str(club.id),
        "events_total": 0,
        "participants_total": 0,
        "partial": False,
        "events": [],
    }
    assert ticketing.requests == []


async def test_ticketing_unavailable_returns_partial_stats(
    client: httpx2.AsyncClient,
    session: AsyncSession,
    ticketing: FakeTicketing,
    private_key: str,
    admin: uuid.UUID,
) -> None:
    club = await add_club(session, "Шахматы", admins=(admin,))
    tournament = await add_event(session, title="Турнир", price=Decimal(500), club_id=club.id)
    ticketing.unavailable = True

    response = await get_stats(client, club.id, private_key, admin)

    assert response.status_code == 200, response.text
    assert without_time(response.json()) == {
        "club_id": str(club.id),
        "events_total": 1,
        "participants_total": None,
        "partial": True,
        "events": [
            {
                "event_id": str(tournament.id),
                "title": "Турнир",
                "date": TODAY.isoformat(),
                "is_free": False,
                "participants": None,
            }
        ],
    }


async def test_only_club_admin_sees_stats(
    client: httpx2.AsyncClient,
    session: AsyncSession,
    ticketing: FakeTicketing,
    private_key: str,
    admin: uuid.UUID,
) -> None:
    club = await add_club(session, "Шахматы", admins=(admin,))
    other_club = await add_club(session, "Го", admins=(uuid.uuid4(),))

    assert (await client.get(f"/v1/clubs/{club.id}/stats")).status_code == 401
    for user_id, club_id in ((uuid.uuid4(), club.id), (admin, other_club.id)):
        response = await get_stats(client, club_id, private_key, user_id)
        assert response.status_code == 403
        assert response.json()["error"] == {
            "code": "forbidden",
            "message": "У вас нет прав на просмотр статистики секции.",
        }
    assert ticketing.requests == []


@pytest.mark.parametrize("club_id", ["blocked", "missing", "not-a-uuid"])
async def test_unavailable_club_is_not_found(
    client: httpx2.AsyncClient,
    session: AsyncSession,
    ticketing: FakeTicketing,
    private_key: str,
    admin: uuid.UUID,
    club_id: str,
) -> None:
    blocked = await add_club(session, "Шахматы", status=ClubStatus.BLOCKED, admins=(admin,))
    target = {"blocked": str(blocked.id), "missing": str(uuid.uuid4())}.get(club_id, club_id)

    response = await get_stats(client, target, private_key, admin)

    assert response.status_code == 404
    assert response.json()["error"] == {"code": "club_not_found", "message": "Секция недоступна."}


async def test_database_unavailable(
    client: httpx2.AsyncClient,
    session: AsyncSession,
    ticketing: FakeTicketing,
    private_key: str,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(session, "scalar", AsyncMock(side_effect=ConnectionError()))

    response = await get_stats(client, uuid.uuid4(), private_key, admin)

    assert response.status_code == 503
    assert response.json()["error"] == {
        "code": "service_unavailable",
        "message": "Статистика секции временно недоступна.",
    }
