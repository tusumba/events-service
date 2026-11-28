import datetime as dt
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tusumba_common.testing import generate_keypair, make_token

from app.models import EventVersion, OutboxMessage, TeamRole
from app.services.events import today_in_novosibirsk
from tests.events_factory import TODAY, add_event, add_member


@pytest.fixture
def private_key(monkeypatch: pytest.MonkeyPatch) -> str:
    private, public = generate_keypair()
    monkeypatch.setenv("JWT_PUBLIC_KEY", public)
    return private


@pytest.fixture
async def api(app: FastAPI, client: httpx2.AsyncClient) -> AsyncIterator[httpx2.AsyncClient]:
    app.dependency_overrides[today_in_novosibirsk] = lambda: TODAY
    yield client


def bearer(private_key: str, user_id: uuid.UUID) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_token(private_key, user_id=str(user_id))}"}


@pytest.mark.parametrize("role", [TeamRole.OWNER, TeamRole.ADMIN, TeamRole.EDITOR])
async def test_edit_preserves_previous_version(
    api: httpx2.AsyncClient, session: AsyncSession, private_key: str, role: TeamRole
) -> None:
    event = await add_event(session)
    old_id = event.current_version_id
    editor = await add_member(session, event, role)
    headers = bearer(private_key, editor)
    url = f"/v1/events/{event.id}"
    response = await api.patch(
        url, json={"description": "Новое описание"}, headers=headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["version_no"] == 2
    public = (await api.get(url)).json()
    assert public["description"] == "Новое описание"
    assert public["current_version_id"] != str(old_id)
    old = await session.get(EventVersion, old_id)
    assert old is not None
    assert old.description == "Описание: Лекция"
    history = await api.get(f"{url}/versions", params={"size": 1}, headers=headers)
    assert history.status_code == 200
    assert history.json()["total"] == 2
    assert history.json()["items"][0]["edited_by"] == str(editor)
    assert history.json()["items"][0]["version_no"] == 2
    outbox = await session.scalars(select(OutboxMessage))
    updated = next(
        row.payload for row in outbox if row.payload["event_type"] == "EventUpdated"
    )
    assert updated["payload"]["edited_by"] == str(editor)


async def test_edit_requires_event_role(
    api: httpx2.AsyncClient, session: AsyncSession, private_key: str
) -> None:
    event = await add_event(session)
    other = await add_event(session)
    outsider = await add_member(session, other, TeamRole.OWNER)
    scanner = await add_member(session, event, TeamRole.SCANNER)
    url = f"/v1/events/{event.id}"
    for user in (outsider, scanner):
        response = await api.patch(
            url, json={"description": "Изменено"}, headers=bearer(private_key, user)
        )
        assert response.status_code == 403
    assert (await api.patch(url, json={"title": "Новое"})).status_code == 401
    history = await api.get(f"{url}/versions", headers=bearer(private_key, outsider))
    assert history.status_code == 403
    assert (await api.get(url)).json()["version_no"] == 1


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"title": " "},
        {"description": None},
        {"place_address": " "},
        {"date": str(TODAY - dt.timedelta(days=1))},
        {"is_free": False},
        {"price": {"amount": 0, "currency": "RUB"}},
    ],
)
async def test_invalid_edits(
    api: httpx2.AsyncClient, session: AsyncSession, private_key: str, body: dict[str, Any]
) -> None:
    event = await add_event(session)
    editor = await add_member(session, event, TeamRole.EDITOR)
    response = await api.patch(
        f"/v1/events/{event.id}", json=body, headers=bearer(private_key, editor)
    )
    assert response.status_code == 422, response.text


async def test_non_text_edit_does_not_create_version(
    api: httpx2.AsyncClient, session: AsyncSession, private_key: str
) -> None:
    event = await add_event(session)
    editor = await add_member(session, event, TeamRole.EDITOR)
    url = f"/v1/events/{event.id}"
    response = await api.patch(
        url,
        json={"place_address": "Бердск", "price": {"amount": 30000, "currency": "RUB"}},
        headers=bearer(private_key, editor),
    )
    assert response.status_code == 200, response.text
    assert response.json()["version_no"] == 1
    assert response.json()["place_address"] == "Бердск"
    assert response.json()["is_free"] is False
    assert response.json()["price"]["amount"] == 30000


async def test_no_change_keeps_version(
    api: httpx2.AsyncClient, session: AsyncSession, private_key: str
) -> None:
    event = await add_event(session)
    editor = await add_member(session, event, TeamRole.EDITOR)
    response = await api.patch(
        f"/v1/events/{event.id}", json={"title": "Лекция"}, headers=bearer(private_key, editor)
    )
    assert response.status_code == 200
    assert response.json()["version_no"] == 1
    assert (await session.scalars(select(OutboxMessage))).first() is None


async def test_past_and_deleted_events_cannot_be_edited(
    api: httpx2.AsyncClient, session: AsyncSession, private_key: str
) -> None:
    for event, expected in (
        (await add_event(session, date=TODAY - dt.timedelta(days=1)), 403),
        (await add_event(session, deleted=True), 404),
    ):
        editor = await add_member(session, event, TeamRole.EDITOR)
        response = await api.patch(
            f"/v1/events/{event.id}",
            json={"title": "Новое"},
            headers=bearer(private_key, editor),
        )
        assert response.status_code == expected
