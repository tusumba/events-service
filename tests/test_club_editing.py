import asyncio
import uuid

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from tusumba_common.testing import generate_keypair, make_token

from app.db import create_engine, create_sessionmaker
from app.models import Club, ClubAdmin, ClubStatus, ClubVersion
from app.settings import Settings
from tests.clubs_factory import add_club


@pytest.fixture
def private_key(monkeypatch: pytest.MonkeyPatch) -> str:
    private, public = generate_keypair()
    monkeypatch.setenv("JWT_PUBLIC_KEY", public)
    return private


def bearer(
    private_key: str, user_id: uuid.UUID, *, roles: list[str] | None = None
) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_token(private_key, user_id=str(user_id), roles=roles)}"}


async def test_admin_edits_club_and_public_reads_use_current_version(
    client: httpx2.AsyncClient,
    session: AsyncSession,
    private_key: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SERVICE_TOKEN", "test-service-token")
    internal_headers = {"X-Service-Token": "test-service-token"}
    editor = uuid.uuid4()
    club = await add_club(
        session,
        "Шахматы",
        admins=(editor,),
        meeting_place="ауд. 3107",
        schedule="Пятница, 18:00",
        contacts={"telegram": "@nsu_chess"},
        photo_path="clubs/chess.webp",
    )
    old_id = club.current_version_id
    history_url = f"/internal/clubs/{club.id}/versions/{old_id}"
    old = await client.get(history_url, headers=internal_headers)
    assert old.status_code == 200, old.text

    changes = {
        "name": "Шахматный клуб",
        "description": "Турниры и занятия",
        "meeting_place": "ауд. 4220",
        "schedule": "Суббота, 14:00",
        "contacts": {"email": "chess@example.org"},
    }
    url = f"/v1/clubs/{club.id}"
    response = await client.patch(url, json=changes, headers=bearer(private_key, editor))

    assert response.status_code == 200, response.text
    updated = response.json()
    new_id = uuid.UUID(updated["current_version_id"])
    assert updated == {
        "id": str(club.id),
        **changes,
        "photo_url": f"{url}/photo?v=chess",
        "current_version_id": str(new_id),
        "version_no": 2,
        "is_admin": True,
    }
    assert new_id != old_id
    await session.refresh(club)
    assert club.current_version_id == new_id
    version = await session.get_one(ClubVersion, new_id)
    assert version.edited_by == editor
    assert version.photo_path == (await session.get_one(ClubVersion, old_id)).photo_path

    page = await client.get(url)
    assert page.status_code == 200, page.text
    assert page.json() == {**updated, "is_admin": False}
    catalog = await client.get("/v1/clubs", params={"query": "Шахматный"})
    assert catalog.status_code == 200, catalog.text
    [card] = catalog.json()["items"]
    assert card["name"] == changes["name"]
    assert card["description"] == changes["description"]
    history = await client.get(history_url, headers=internal_headers)
    assert history.status_code == 200, history.text
    assert history.json() == old.json()


async def test_sequential_partial_edits_preserve_omitted_fields(
    client: httpx2.AsyncClient, session: AsyncSession, private_key: str
) -> None:
    editor = uuid.uuid4()
    club = await add_club(
        session, "Шахматы", admins=(editor,), contacts={"telegram": "@chess"}, schedule="Пятница"
    )
    url = f"/v1/clubs/{club.id}"
    headers = bearer(private_key, editor)
    initial = (await client.get(url, headers=headers)).json()

    schedule = await client.patch(url, json={"schedule": "Суббота"}, headers=headers)
    assert schedule.status_code == 200, schedule.text
    second = schedule.json()
    assert second == {
        **initial,
        "schedule": "Суббота",
        "current_version_id": second["current_version_id"],
        "version_no": 2,
    }
    contacts = await client.patch(url, json={"contacts": {}}, headers=headers)
    assert contacts.status_code == 200, contacts.text
    third = contacts.json()
    assert third == {
        **second,
        "contacts": {},
        "current_version_id": third["current_version_id"],
        "version_no": 3,
    }
    repeated = await client.patch(url, json={"contacts": {}}, headers=headers)
    assert repeated.status_code == 200, repeated.text
    fourth = repeated.json()
    assert fourth == {
        **third,
        "current_version_id": fourth["current_version_id"],
        "version_no": 4,
    }
    versions = await session.scalars(
        select(ClubVersion).where(ClubVersion.club_id == club.id).order_by(ClubVersion.version_no)
    )
    assert [str(version.id) for version in versions] == [
        page["current_version_id"] for page in (initial, second, third, fourth)
    ]


async def test_only_admin_of_published_club_can_edit(
    client: httpx2.AsyncClient, session: AsyncSession, private_key: str
) -> None:
    editor, other_admin = uuid.uuid4(), uuid.uuid4()
    club = await add_club(session, "Шахматы", admins=(editor,))
    await add_club(session, "Другая секция", admins=(other_admin,))
    blocked = await add_club(session, "Заблокирована", status=ClubStatus.BLOCKED, admins=(editor,))
    editor_headers = bearer(private_key, editor)
    original = (await client.get(f"/v1/clubs/{club.id}")).json()
    for club_id, headers, status, code in (
        (club.id, {}, 401, "not_authenticated"),
        (club.id, bearer(private_key, other_admin, roles=["moderator"]), 403, "forbidden"),
        (blocked.id, editor_headers, 404, "club_not_found"),
        (uuid.uuid4(), editor_headers, 404, "club_not_found"),
        ("invalid-id", editor_headers, 404, "club_not_found"),
    ):
        response = await client.patch(
            f"/v1/clubs/{club_id}", json={"schedule": "Суббота"}, headers=headers
        )
        assert response.status_code == status, response.text
        assert response.json()["error"]["code"] == code

    assert (await client.get(f"/v1/clubs/{club.id}")).json() == original
    versions = await session.scalars(
        select(ClubVersion.version_no).order_by(ClubVersion.version_no)
    )
    assert list(versions) == [1, 1, 1]


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"name": " "},
        {"name": None},
        {"name": "а" * 256},
        {"description": " "},
        {"description": None},
        {"description": "а" * 1001},
        {"meeting_place": "а" * 501},
        {"schedule": "а" * 1001},
        {"schedule": None},
        {"contacts": {"telegram": 42}},
        {"edited_by": str(uuid.UUID(int=1))},
        {"description": "Новое описание", "schedule": 42},
    ],
)
async def test_invalid_edit_leaves_club_and_history_unchanged(
    client: httpx2.AsyncClient, session: AsyncSession, private_key: str, changes: dict[str, object]
) -> None:
    editor = uuid.uuid4()
    club = await add_club(session, "Шахматы", admins=(editor,))
    url = f"/v1/clubs/{club.id}"
    original = (await client.get(url)).json()

    response = await client.patch(url, json=changes, headers=bearer(private_key, editor))

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "validation_error"
    assert (await client.get(url)).json() == original
    versions = await session.scalars(
        select(ClubVersion.version_no).where(ClubVersion.club_id == club.id)
    )
    assert list(versions) == [1]


async def test_save_failure_rolls_back_version_and_pointer(
    client: httpx2.AsyncClient,
    session: AsyncSession,
    private_key: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    editor = uuid.uuid4()
    club = await add_club(session, "Шахматы", admins=(editor,))
    club_id = club.id
    old_id = club.current_version_id
    await session.commit()

    async def fail_after_flush() -> None:
        await session.flush()
        await session.execute(text("SELECT 1 / 0"))

    monkeypatch.setattr(session, "commit", fail_after_flush)
    url = f"/v1/clubs/{club_id}"
    response = await client.patch(
        url, json={"schedule": "Суббота"}, headers=bearer(private_key, editor)
    )

    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "service_unavailable"
    page = (await client.get(url)).json()
    assert page["current_version_id"] == str(old_id)
    assert page["schedule"] is None
    versions = await session.scalars(select(ClubVersion.id).where(ClubVersion.club_id == club_id))
    assert list(versions) == [old_id]


async def test_concurrent_edits_build_on_latest_committed_version(
    app: FastAPI, settings: Settings, private_key: str
) -> None:
    first_editor, second_editor = uuid.uuid4(), uuid.uuid4()
    engine = create_engine(settings)
    sessions = create_sessionmaker(engine)
    app.state.sessionmaker = sessions
    club_id = None
    try:
        async with sessions.begin() as session:
            club = await add_club(session, "Шахматы", admins=(first_editor, second_editor))
        club_id = club.id
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test"
        ) as client:
            url = f"/v1/clubs/{club_id}"
            edits = (
                ({"schedule": "Суббота"}, first_editor),
                ({"meeting_place": "ауд. 4220"}, second_editor),
            )
            responses = await asyncio.gather(
                *(
                    client.patch(url, json=changes, headers=bearer(private_key, editor))
                    for changes, editor in edits
                )
            )
            for response in responses:
                assert response.status_code == 200, response.text
            results = [response.json() for response in responses]
            assert sorted(result["version_no"] for result in results) == [2, 3]
            latest = next(result for result in results if result["version_no"] == 3)
            assert latest["schedule"] == "Суббота"
            assert latest["meeting_place"] == "ауд. 4220"
            assert (await client.get(url)).json() == {**latest, "is_admin": False}

        async with sessions() as session:
            stored_club = await session.get_one(Club, club_id)
            assert str(stored_club.current_version_id) == latest["current_version_id"]
            for result, (_, editor) in zip(results, edits, strict=True):
                version = await session.get_one(
                    ClubVersion, uuid.UUID(result["current_version_id"])
                )
                assert version.edited_by == editor
    finally:
        if club_id is not None:
            async with sessions.begin() as session:
                await session.execute(delete(ClubAdmin).where(ClubAdmin.club_id == club_id))
                await session.execute(delete(ClubVersion).where(ClubVersion.club_id == club_id))
                await session.execute(delete(Club).where(Club.id == club_id))
        await engine.dispose()
