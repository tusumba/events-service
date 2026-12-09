import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import timedelta

import httpx2
import pytest
from fastapi import FastAPI
from faststream.rabbit import RabbitBroker, RabbitQueue
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tusumba_common.testing import generate_keypair, make_token
from tusumba_contracts import TeamInvitationSent, parse_envelope

from app.db import create_engine, create_sessionmaker
from app.events import EVENT_EXCHANGE, publish_pending
from app.models import (
    Event,
    EventTeamMember,
    EventVersion,
    InvitationStatus,
    OutboxMessage,
    TeamInvitation,
    TeamRole,
)
from app.settings import Settings
from tests.events_factory import add_event, add_member, add_version

SERVICE_TOKEN = "test-service-token"  # noqa: S105 - тестовое значение
Auth = Callable[..., dict[str, str]]


@pytest.fixture
def auth(monkeypatch: pytest.MonkeyPatch) -> Auth:
    private, public = generate_keypair()
    monkeypatch.setenv("JWT_PUBLIC_KEY", public)
    monkeypatch.setenv("SERVICE_TOKEN", SERVICE_TOKEN)

    def headers(user_id: uuid.UUID, *, roles: list[str] | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {make_token(private, user_id=str(user_id), roles=roles)}"}

    return headers


async def add_invitation(
    session: AsyncSession,
    event: Event,
    invitee: uuid.UUID,
    owner: uuid.UUID,
    role: TeamRole = TeamRole.EDITOR,
    status: InvitationStatus = InvitationStatus.PENDING,
) -> TeamInvitation:
    invitation = TeamInvitation(
        event_id=event.id, invitee_user_id=invitee, invited_by=owner, role=role, status=status
    )
    session.add(invitation)
    await session.flush()
    return invitation


async def read_role(client: httpx2.AsyncClient, event: Event, user_id: uuid.UUID) -> str | None:
    response = await client.get(
        f"/internal/events/{event.id}/permissions",
        params={"user_id": str(user_id)},
        headers={"X-Service-Token": SERVICE_TOKEN},
    )
    assert response.status_code == 200, response.text
    role: str | None = response.json().get("role")
    return role


def assert_error(response: httpx2.Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


async def test_owner_reads_changes_and_removes_members_in_one_event(
    client: httpx2.AsyncClient, session: AsyncSession, auth: Auth
) -> None:
    event = await add_event(session)
    other_event = await add_event(session)
    owner = await add_member(session, event, TeamRole.OWNER)
    editor = await add_member(session, event, TeamRole.EDITOR)
    await add_member(session, other_event, TeamRole.ADMIN, editor)
    scanner = await add_member(session, event, TeamRole.SCANNER)
    pending = await add_invitation(session, event, uuid.uuid4(), owner)
    await add_invitation(session, event, uuid.uuid4(), owner, status=InvitationStatus.DECLINED)

    path = f"/v1/events/{event.id}/team"
    headers = auth(owner)
    response = await client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["event_id"] == str(event.id)
    assert {member["user_id"]: member["role"] for member in body["members"]} == {
        str(owner): "owner",
        str(editor): "editor",
        str(scanner): "scanner",
    }
    assert [invitation["id"] for invitation in body["invitations"]] == [str(pending.id)]

    target = f"{path}/{editor}"
    response = await client.patch(target, headers=headers, json={"role": "admin"})
    assert response.status_code == 200, response.text
    assert response.json()["role"] == "admin"
    assert await read_role(client, event, editor) == "admin"
    assert await read_role(client, other_event, editor) == "admin"
    removed = await client.delete(target, headers=headers)
    assert removed.status_code == 204, removed.text
    assert await read_role(client, event, editor) is None
    assert await read_role(client, other_event, editor) == "admin"


async def test_only_local_owner_manages_members(
    client: httpx2.AsyncClient, session: AsyncSession, auth: Auth
) -> None:
    event, other_event = await add_event(session), await add_event(session)
    owner = await add_member(session, event, TeamRole.OWNER)
    admin = await add_member(session, event, TeamRole.ADMIN)
    editor = await add_member(session, event, TeamRole.EDITOR)
    other_owner = await add_member(session, other_event, TeamRole.OWNER)
    moderator = uuid.uuid4()
    path = f"/v1/events/{event.id}/team"
    target = f"{path}/{editor}"
    for headers, status, code in (
        ({}, 401, "not_authenticated"),
        (auth(admin), 403, "forbidden"),
        (auth(editor), 403, "forbidden"),
        (auth(other_owner), 403, "forbidden"),
        (auth(moderator, roles=["moderator"]), 403, "forbidden"),
    ):
        assert_error(await client.get(path, headers=headers), status, code)
        assert_error(
            await client.patch(target, headers=headers, json={"role": "owner"}), status, code
        )
        assert_error(await client.delete(target, headers=headers), status, code)
        assert_error(
            await client.post(
                f"{path}/invitations",
                headers=headers,
                json={"user_id": str(uuid.uuid4()), "role": "editor"},
            ),
            status,
            code,
        )
    assert_error(
        await client.get(f"/v1/events/{uuid.uuid4()}/team", headers=auth(owner)),
        404,
        "event_not_found",
    )
    assert_error(
        await client.delete(f"{path}/{uuid.uuid4()}", headers=auth(owner)),
        404,
        "team_member_not_found",
    )
    assert_error(
        await client.patch(target, headers=auth(owner), json={"role": "scanner"}),
        422,
        "validation_error",
    )
    assert await read_role(client, event, editor) == "editor"


async def test_last_owner_can_transfer_ownership_before_leaving(
    client: httpx2.AsyncClient, session: AsyncSession, auth: Auth
) -> None:
    event = await add_event(session)
    owner = await add_member(session, event, TeamRole.OWNER)
    editor = await add_member(session, event, TeamRole.EDITOR)
    path = f"/v1/events/{event.id}/team"
    owner_path = f"{path}/{owner}"
    assert_error(await client.delete(owner_path, headers=auth(owner)), 409, "last_owner")
    assert_error(
        await client.patch(owner_path, headers=auth(owner), json={"role": "admin"}),
        409,
        "last_owner",
    )

    promote = await client.patch(f"{path}/{editor}", headers=auth(owner), json={"role": "owner"})
    assert promote.status_code == 200, promote.text
    assert promote.json()["role"] == "owner"
    removed = await client.delete(owner_path, headers=auth(owner))
    assert removed.status_code == 204, removed.text
    assert await read_role(client, event, owner) is None
    assert await read_role(client, event, editor) == "owner"
    assert (await client.get(path, headers=auth(editor))).status_code == 200


async def test_invitations_are_private_and_pending_list_is_paginated(
    client: httpx2.AsyncClient, session: AsyncSession, auth: Auth
) -> None:
    first, second = (
        await add_event(session, title="Встреча"),
        await add_event(session, title="Лекция"),
    )
    owner = uuid.uuid4()
    invitee, stranger = uuid.uuid4(), uuid.uuid4()
    earlier = await add_invitation(session, first, invitee, owner)
    later = await add_invitation(session, second, invitee, owner)
    later.created_at = earlier.created_at + timedelta(seconds=1)
    await add_invitation(session, first, stranger, owner)
    await add_invitation(session, first, invitee, owner, status=InvitationStatus.ACCEPTED)
    await session.flush()
    path = "/v1/team-invitations"
    assert_error(await client.get(path), 401, "not_authenticated")
    headers = auth(invitee)
    response = await client.get(path, params={"size": 1}, headers=headers)
    assert response.status_code == 200, response.text
    page = response.json()
    assert (page["total"], page["page"], page["size"]) == (2, 1, 1)
    assert [(item["id"], item["event_title"]) for item in page["items"]] == [
        (str(later.id), "Лекция")
    ]
    response = await client.get(path, params={"page": 2, "size": 1}, headers=headers)
    assert [item["id"] for item in response.json()["items"]] == [str(earlier.id)]
    for action in ("accept", "decline"):
        assert_error(
            await client.post(f"{path}/{later.id}/{action}", headers=auth(stranger)),
            404,
            "invitation_not_found",
        )
        assert_error(
            await client.post(f"{path}/{uuid.uuid4()}/{action}", headers=headers),
            404,
            "invitation_not_found",
        )


@pytest.mark.parametrize("role", [TeamRole.OWNER, TeamRole.ADMIN, TeamRole.EDITOR])
async def test_accept_assigns_invited_role_only_on_the_invited_event(
    client: httpx2.AsyncClient, session: AsyncSession, auth: Auth, role: TeamRole
) -> None:
    event, other_event = await add_event(session), await add_event(session)
    owner = await add_member(session, event, TeamRole.OWNER)
    invitee = await add_member(session, other_event, TeamRole.EDITOR)
    version = await add_version(session, event, "Обновлённое название")
    create_path = f"/v1/events/{event.id}/team/invitations"
    body = {"user_id": str(invitee), "role": role.value}
    created = await client.post(create_path, headers=auth(owner), json=body)
    assert created.status_code == 201, created.text
    invitation_id = uuid.UUID(created.json()["id"])
    invitation = await session.get_one(TeamInvitation, invitation_id)
    assert created.json()["status"] == "pending"
    assert created.json()["event_title"] == version.title
    assert created.json()["invitee_user_id"] == str(invitee)
    assert await read_role(client, event, invitee) is None
    assert await read_role(client, other_event, invitee) == "editor"
    assert_error(
        await client.post(create_path, headers=auth(owner), json=body),
        409,
        "invitation_already_sent",
    )
    [message] = (await session.scalars(select(OutboxMessage))).all()
    payload = parse_envelope(message.payload).payload
    assert isinstance(payload, TeamInvitationSent)
    assert message.routing_key == TeamInvitationSent.routing_key
    assert payload.invitation_id == invitation_id
    assert payload.event_id == event.id
    assert payload.event_title == version.title
    assert payload.invited_by == owner
    assert payload.invitee_user_id == invitee
    assert payload.role == role.value

    path = f"/v1/team-invitations/{invitation.id}/accept"
    headers = auth(invitee)
    incoming = await client.get("/v1/team-invitations", headers=headers)
    assert incoming.status_code == 200, incoming.text
    assert incoming.json()["items"] == [created.json()]
    response = await client.post(path, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["role"] == role.value
    assert invitation.status == InvitationStatus.ACCEPTED
    assert await read_role(client, event, invitee) == role.value
    assert await read_role(client, other_event, invitee) == "editor"
    assert_error(await client.post(path, headers=headers), 409, "invitation_already_processed")
    assert (await client.get("/v1/team-invitations", headers=headers)).json()["items"] == []


async def test_decline_never_grants_membership(
    client: httpx2.AsyncClient, session: AsyncSession, auth: Auth
) -> None:
    event = await add_event(session)
    owner = await add_member(session, event, TeamRole.OWNER)
    invitee = uuid.uuid4()
    invitation = await add_invitation(session, event, invitee, owner)
    path = f"/v1/team-invitations/{invitation.id}"
    headers = auth(invitee)
    response = await client.post(f"{path}/decline", headers=headers)
    assert response.status_code == 204, response.text
    assert invitation.status == InvitationStatus.DECLINED
    assert await read_role(client, event, invitee) is None
    for action in ("accept", "decline"):
        assert_error(
            await client.post(f"{path}/{action}", headers=headers),
            409,
            "invitation_already_processed",
        )
    repeated = await client.post(
        f"/v1/events/{event.id}/team/invitations",
        headers=auth(owner),
        json={"user_id": str(invitee), "role": "owner"},
    )
    assert repeated.status_code == 201, repeated.text
    assert repeated.json()["id"] != str(invitation.id)
    assert invitation.status == InvitationStatus.DECLINED


@pytest.mark.parametrize(
    "body",
    [
        {"role": "editor"},
        {"user_id": "not-a-uuid", "role": "editor"},
        {"email": "invalid-email", "role": "editor"},
        {"email": "a,b@example.org", "role": "editor"},
        {"email": "member@example.org", "role": "scanner"},
        {"user_id": None, "email": "member@example.org", "role": "editor"},
    ],
)
async def test_invalid_invitation_leaves_no_rows(
    client: httpx2.AsyncClient,
    session: AsyncSession,
    auth: Auth,
    body: dict[str, object],
) -> None:
    event = await add_event(session)
    owner = await add_member(session, event, TeamRole.OWNER)
    response = await client.post(
        f"/v1/events/{event.id}/team/invitations", headers=auth(owner), json=body
    )
    assert_error(response, 422, "validation_error")
    assert await session.scalar(select(TeamInvitation.id)) is None
    assert await session.scalar(select(OutboxMessage.id)) is None


async def test_email_invitation_queues_delivery_to_address_without_granting_access(
    client: httpx2.AsyncClient, session: AsyncSession, auth: Auth
) -> None:
    event = await add_event(session, title="Командный турнир")
    owner = await add_member(session, event, TeamRole.OWNER)
    headers = auth(owner)
    path = f"/v1/events/{event.id}/team/invitations"
    email = "Editor@Example.org"
    created = await client.post(path, headers=headers, json={"email": email, "role": "editor"})
    assert created.status_code == 201, created.text
    invitation = created.json()
    assert invitation["invitee_email"] == email
    assert invitation["invitee_user_id"] is None
    assert invitation["status"] == "pending"

    duplicate = await client.post(
        path, headers=headers, json={"email": email.lower(), "role": "admin"}
    )
    assert_error(duplicate, 409, "invitation_already_sent")
    [message] = (await session.scalars(select(OutboxMessage))).all()
    payload = parse_envelope(message.payload).payload
    assert isinstance(payload, TeamInvitationSent)
    assert message.routing_key == TeamInvitationSent.routing_key
    assert str(payload.invitation_id) == invitation["id"]
    assert payload.event_title == "Командный турнир"
    assert payload.invitee_email == email
    assert payload.invitee_user_id is None
    assert payload.role == "editor"

    account = uuid.uuid4()
    account_headers = auth(account)
    for action in ("accept", "decline"):
        response = await client.post(
            f"/v1/team-invitations/{invitation['id']}/{action}", headers=account_headers
        )
        assert_error(response, 404, "invitation_not_found")
    assert await read_role(client, event, account) is None


async def test_inviting_existing_member_reports_current_role(
    client: httpx2.AsyncClient, session: AsyncSession, auth: Auth
) -> None:
    event = await add_event(session)
    owner = await add_member(session, event, TeamRole.OWNER)
    member = await add_member(session, event, TeamRole.ADMIN)
    response = await client.post(
        f"/v1/events/{event.id}/team/invitations",
        headers=auth(owner),
        json={"user_id": str(member), "role": "owner"},
    )
    assert_error(response, 409, "already_in_team")
    assert response.json()["error"]["details"] == [{"field": "role", "message": "admin"}]
    assert await session.scalar(select(TeamInvitation.id)) is None
    assert await session.scalar(select(OutboxMessage.id)) is None


async def test_accept_refuses_member_and_keeps_existing_role(
    client: httpx2.AsyncClient, session: AsyncSession, auth: Auth
) -> None:
    event = await add_event(session)
    owner = await add_member(session, event, TeamRole.OWNER)
    member = await add_member(session, event, TeamRole.ADMIN)
    invitation = await add_invitation(session, event, member, owner, TeamRole.OWNER)

    response = await client.post(
        f"/v1/team-invitations/{invitation.id}/accept", headers=auth(member)
    )

    assert_error(response, 409, "already_in_team")
    assert response.json()["error"]["details"] == [{"field": "role", "message": "admin"}]
    assert await read_role(client, event, member) == "admin"
    assert invitation.status == InvitationStatus.PENDING


@pytest.fixture
async def committed_team(
    app: FastAPI, settings: Settings
) -> AsyncIterator[tuple[httpx2.AsyncClient, async_sessionmaker[AsyncSession], Event, uuid.UUID]]:
    engine = create_engine(settings)
    sessions = create_sessionmaker(engine)
    app.state.sessionmaker = sessions
    try:
        async with sessions.begin() as session:
            event = await add_event(session)
            owner = await add_member(session, event, TeamRole.OWNER)
        try:
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://test",
            ) as client:
                yield client, sessions, event, owner
        finally:
            async with sessions.begin() as session:
                await session.execute(
                    delete(OutboxMessage).where(
                        OutboxMessage.payload["payload"]["event_id"].astext == str(event.id)
                    )
                )
                await session.execute(
                    delete(TeamInvitation).where(TeamInvitation.event_id == event.id)
                )
                await session.execute(
                    delete(EventTeamMember).where(EventTeamMember.event_id == event.id)
                )
                await session.execute(delete(EventVersion).where(EventVersion.event_id == event.id))
                await session.execute(delete(Event).where(Event.id == event.id))
    finally:
        await engine.dispose()


async def test_email_invitation_reaches_notifications_routing_key(
    committed_team: tuple[httpx2.AsyncClient, async_sessionmaker[AsyncSession], Event, uuid.UUID],
    auth: Auth,
    rabbitmq_url: str,
) -> None:
    client, sessions, event, owner = committed_team
    broker = RabbitBroker(rabbitmq_url)
    received: asyncio.Queue[TeamInvitationSent] = asyncio.Queue()

    @broker.subscriber(
        RabbitQueue(
            f"events.test_team_invitation.{event.id}",
            routing_key=TeamInvitationSent.routing_key,
            exclusive=True,
        ),
        EVENT_EXCHANGE,
    )
    async def receive(message: dict[str, object]) -> None:
        payload = parse_envelope(message).payload
        assert isinstance(payload, TeamInvitationSent)
        await received.put(payload)

    await broker.start()
    try:
        email = "member@example.org"
        created = await client.post(
            f"/v1/events/{event.id}/team/invitations",
            headers=auth(owner),
            json={"email": email, "role": "editor"},
        )
        assert created.status_code == 201, created.text
        assert await publish_pending(sessions, broker, limit=1) == 1
        payload = await asyncio.wait_for(received.get(), timeout=10)
        assert str(payload.invitation_id) == created.json()["id"]
        assert payload.invitee_email == email
        assert payload.invitee_user_id is None
    finally:
        await broker.stop()


@pytest.mark.parametrize("field", ["user_id", "email"])
async def test_concurrent_invites_create_one_pending_invitation_and_outbox_record(
    committed_team: tuple[httpx2.AsyncClient, async_sessionmaker[AsyncSession], Event, uuid.UUID],
    auth: Auth,
    field: str,
) -> None:
    client, sessions, event, owner = committed_team
    path = f"/v1/events/{event.id}/team/invitations"
    headers = auth(owner)
    recipient = str(uuid.uuid4()) if field == "user_id" else "Editor@Example.org"
    first_body = {field: recipient, "role": "editor"}
    second_body = {field: recipient.lower(), "role": "editor"}
    first, second = await asyncio.gather(
        client.post(path, headers=headers, json=first_body),
        client.post(path, headers=headers, json=second_body),
    )
    assert sorted([first.status_code, second.status_code]) == [201, 409]
    failed = second if first.status_code == 201 else first
    assert_error(failed, 409, "invitation_already_sent")
    async with sessions() as session:
        invitations = await session.scalars(
            select(TeamInvitation).where(TeamInvitation.event_id == event.id)
        )
        events = await session.scalars(
            select(OutboxMessage).where(
                OutboxMessage.payload["payload"]["event_id"].astext == str(event.id)
            )
        )
        [invitation] = invitations.all()
        assert invitation.status == InvitationStatus.PENDING
        [message] = events.all()
        assert message.payload["payload"]["invitation_id"] == str(invitation.id)


@pytest.mark.parametrize("second_action", ["accept", "decline"])
async def test_concurrent_answers_allow_only_one_transition(
    committed_team: tuple[httpx2.AsyncClient, async_sessionmaker[AsyncSession], Event, uuid.UUID],
    auth: Auth,
    second_action: str,
) -> None:
    client, sessions, event, owner = committed_team
    invitee = uuid.uuid4()
    async with sessions.begin() as session:
        invitation = await add_invitation(session, event, invitee, owner)
    headers = auth(invitee)
    path = f"/v1/team-invitations/{invitation.id}"
    accepted, other = await asyncio.gather(
        client.post(f"{path}/accept", headers=headers),
        client.post(f"{path}/{second_action}", headers=headers),
    )
    assert sum(response.is_success for response in (accepted, other)) == 1
    failed = other if accepted.is_success else accepted
    assert_error(failed, 409, "invitation_already_processed")
    expected = InvitationStatus.DECLINED if other.status_code == 204 else InvitationStatus.ACCEPTED
    async with sessions() as session:
        stored = await session.get_one(TeamInvitation, invitation.id)
        assert stored.status == expected
        member = await session.get(EventTeamMember, (event.id, invitee))
        assert (member is not None) == (expected == InvitationStatus.ACCEPTED)


async def test_concurrent_owner_changes_cannot_leave_team_without_owner(
    committed_team: tuple[httpx2.AsyncClient, async_sessionmaker[AsyncSession], Event, uuid.UUID],
    auth: Auth,
) -> None:
    client, sessions, event, first_owner = committed_team
    async with sessions.begin() as session:
        second_owner = await add_member(session, event, TeamRole.OWNER)

    path = f"/v1/events/{event.id}/team"
    removed, demoted = await asyncio.gather(
        client.delete(f"{path}/{first_owner}", headers=auth(first_owner)),
        client.patch(f"{path}/{second_owner}", headers=auth(second_owner), json={"role": "admin"}),
    )
    assert sum(response.is_success for response in (removed, demoted)) == 1
    assert_error(demoted if removed.is_success else removed, 409, "last_owner")
    async with sessions() as session:
        owners = await session.scalars(
            select(EventTeamMember.user_id).where(
                EventTeamMember.event_id == event.id, EventTeamMember.role == TeamRole.OWNER
            )
        )
        assert len(owners.all()) == 1


async def fail_after_flush(session: AsyncSession) -> None:
    await session.flush()
    await session.execute(text("SELECT 1 / 0"))


async def test_failed_accept_rolls_back_member_and_invitation_status(
    committed_team: tuple[httpx2.AsyncClient, async_sessionmaker[AsyncSession], Event, uuid.UUID],
    auth: Auth,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sessions, event, owner = committed_team
    invitee = uuid.uuid4()
    async with sessions.begin() as session:
        invitation = await add_invitation(session, event, invitee, owner)

    monkeypatch.setattr(AsyncSession, "commit", fail_after_flush)
    response = await client.post(
        f"/v1/team-invitations/{invitation.id}/accept", headers=auth(invitee)
    )
    assert_error(response, 500, "internal_error")
    async with sessions() as session:
        stored = await session.get_one(TeamInvitation, invitation.id)
        assert stored.status == InvitationStatus.PENDING
        assert await session.get(EventTeamMember, (event.id, invitee)) is None


async def test_failed_invitation_rolls_back_invitation_and_outbox(
    committed_team: tuple[httpx2.AsyncClient, async_sessionmaker[AsyncSession], Event, uuid.UUID],
    auth: Auth,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sessions, event, owner = committed_team
    monkeypatch.setattr(AsyncSession, "commit", fail_after_flush)
    response = await client.post(
        f"/v1/events/{event.id}/team/invitations",
        headers=auth(owner),
        json={"user_id": str(uuid.uuid4()), "role": "editor"},
    )
    assert_error(response, 500, "internal_error")
    async with sessions() as session:
        assert (
            await session.scalar(
                select(TeamInvitation.id).where(TeamInvitation.event_id == event.id)
            )
            is None
        )
        assert (
            await session.scalar(
                select(OutboxMessage.id).where(
                    OutboxMessage.payload["payload"]["event_id"].astext == str(event.id)
                )
            )
            is None
        )
