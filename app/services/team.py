import uuid

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from tusumba_common import ApiError
from tusumba_contracts import TeamInvitationSent

from app.events import enqueue_event
from app.models import (
    Event,
    EventTeamMember,
    EventVersion,
    InvitationStatus,
    LifecycleStatus,
    TeamInvitation,
    TeamRole,
)
from app.repositories.events import EventRepository
from app.schemas.team import (
    Team,
    TeamInvitationCreate,
    TeamInvitationOut,
    TeamInvitationPage,
    TeamMember,
)


def _event_not_found() -> ApiError:
    return ApiError(404, "event_not_found", "Мероприятие недоступно.")


def _invitation_not_found() -> ApiError:
    return ApiError(404, "invitation_not_found", "Приглашение не найдено.")


def _already_in_team(role: TeamRole) -> ApiError:
    return ApiError(
        409,
        "already_in_team",
        "Пользователь уже состоит в команде.",
        details=[{"field": "role", "message": role.value}],
    )


async def _require_owner(
    repository: EventRepository, event_id: uuid.UUID, actor: uuid.UUID
) -> None:
    if await repository.member_role(event_id, actor) != TeamRole.OWNER:
        raise ApiError(403, "forbidden", "У вас нет прав на управление командой мероприятия.")


async def _lock_event_for_owner(
    session: AsyncSession, event_id: uuid.UUID, actor: uuid.UUID
) -> Event:
    repository = EventRepository(session)
    event = await repository.lock(event_id)
    if event is None:
        raise _event_not_found()
    await _require_owner(repository, event_id, actor)
    return event


async def get_team(session: AsyncSession, event_id: uuid.UUID, actor: uuid.UUID) -> Team:
    repository = EventRepository(session)
    row = await repository.get(event_id)
    if row is None:
        raise _event_not_found()
    await _require_owner(repository, event_id, actor)
    _, version = row
    members = await session.scalars(
        select(EventTeamMember)
        .where(EventTeamMember.event_id == event_id)
        .order_by(EventTeamMember.added_at, EventTeamMember.user_id)
    )
    invitations = await session.scalars(
        select(TeamInvitation)
        .where(
            TeamInvitation.event_id == event_id, TeamInvitation.status == InvitationStatus.PENDING
        )
        .order_by(TeamInvitation.created_at.desc(), TeamInvitation.id.desc())
    )
    return Team(
        event_id=event_id,
        members=[TeamMember.model_validate(member) for member in members],
        invitations=[
            TeamInvitationOut.from_invitation(invite, version.title) for invite in invitations
        ],
    )


async def create_invitation(
    session: AsyncSession, event_id: uuid.UUID, actor: uuid.UUID, body: TeamInvitationCreate
) -> TeamInvitationOut:
    event = await _lock_event_for_owner(session, event_id, actor)
    invitee = body.user_id

    if invitee is not None:
        existing_role = await EventRepository(session).member_role(event_id, invitee)
        if existing_role is not None:
            raise _already_in_team(existing_role)
        recipient = TeamInvitation.invitee_user_id == invitee
    else:
        recipient = func.lower(TeamInvitation.invitee_email) == func.lower(body.email)
    pending = await session.scalar(
        select(TeamInvitation.id).where(
            TeamInvitation.event_id == event_id,
            TeamInvitation.status == InvitationStatus.PENDING,
            recipient,
        )
    )
    if pending is not None:
        raise ApiError(409, "invitation_already_sent", "Приглашение уже ожидает ответа.")

    version = await session.get_one(EventVersion, event.current_version_id)
    invitation = TeamInvitation(
        id=uuid.uuid4(),
        event_id=event_id,
        invitee_user_id=invitee,
        invitee_email=body.email,
        invited_by=actor,
        role=TeamRole(body.role),
        status=InvitationStatus.PENDING,
    )
    session.add(invitation)
    enqueue_event(
        session,
        TeamInvitationSent(
            invitation_id=invitation.id,
            event_id=event_id,
            event_title=version.title,
            invitee_user_id=invitee,
            invitee_email=body.email,
            role=body.role,
            invited_by=actor,
        ),
    )
    await session.commit()
    return TeamInvitationOut.from_invitation(invitation, version.title)


async def list_invitations(
    session: AsyncSession, invitee: uuid.UUID, page: int, size: int
) -> TeamInvitationPage:
    statement = (
        select(TeamInvitation, EventVersion.title)
        .join(Event, Event.id == TeamInvitation.event_id)
        .join(EventVersion, EventVersion.id == Event.current_version_id)
        .where(
            TeamInvitation.invitee_user_id == invitee,
            TeamInvitation.status == InvitationStatus.PENDING,
            Event.lifecycle_status == LifecycleStatus.ACTIVE,
        )
    )
    total = await session.scalar(select(func.count()).select_from(statement.subquery()))
    rows = await session.execute(
        statement.order_by(TeamInvitation.created_at.desc(), TeamInvitation.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    )
    return TeamInvitationPage(
        items=[TeamInvitationOut.from_invitation(invite, title) for invite, title in rows],
        total=total or 0,
        page=page,
        size=size,
    )


async def _lock_pending_invitation(
    session: AsyncSession, invitation_id: uuid.UUID, invitee: uuid.UUID
) -> TeamInvitation:
    event_id = await session.scalar(
        select(TeamInvitation.event_id).where(
            TeamInvitation.id == invitation_id, TeamInvitation.invitee_user_id == invitee
        )
    )
    # У изменений состава и приглашений один порядок блокировки: сначала строка мероприятия.
    if event_id is None or await EventRepository(session).lock(event_id) is None:
        raise _invitation_not_found()
    invitation = await session.get_one(TeamInvitation, invitation_id, populate_existing=True)
    if invitation.status != InvitationStatus.PENDING:
        raise ApiError(409, "invitation_already_processed", "Приглашение уже обработано.")
    return invitation


async def accept_invitation(
    session: AsyncSession, invitation_id: uuid.UUID, invitee: uuid.UUID
) -> TeamMember:
    invitation = await _lock_pending_invitation(session, invitation_id, invitee)
    event_id = invitation.event_id
    role = await EventRepository(session).member_role(event_id, invitee)
    if role is not None:
        raise _already_in_team(role)
    member = EventTeamMember(event_id=event_id, user_id=invitee, role=invitation.role)
    session.add(member)
    invitation.status = InvitationStatus.ACCEPTED
    await session.commit()
    return TeamMember.model_validate(member)


async def decline_invitation(
    session: AsyncSession, invitation_id: uuid.UUID, invitee: uuid.UUID
) -> None:
    invitation = await _lock_pending_invitation(session, invitation_id, invitee)
    invitation.status = InvitationStatus.DECLINED
    await session.commit()


async def _member_for_change(
    session: AsyncSession, event_id: uuid.UUID, actor: uuid.UUID, target: uuid.UUID
) -> EventTeamMember:
    await _lock_event_for_owner(session, event_id, actor)
    member = await session.get(EventTeamMember, (event_id, target), populate_existing=True)
    if member is None:
        raise ApiError(404, "team_member_not_found", "Пользователь не состоит в команде.")
    return member


async def _protect_last_owner(session: AsyncSession, member: EventTeamMember) -> None:
    if member.role != TeamRole.OWNER:
        return
    other_owner = select(
        exists().where(
            EventTeamMember.event_id == member.event_id,
            EventTeamMember.user_id != member.user_id,
            EventTeamMember.role == TeamRole.OWNER,
        )
    )
    if not await session.scalar(other_owner):
        raise ApiError(409, "last_owner", "Нельзя удалить или понизить последнего владельца.")


async def update_member(
    session: AsyncSession, event_id: uuid.UUID, actor: uuid.UUID, target: uuid.UUID, role: TeamRole
) -> TeamMember:
    member = await _member_for_change(session, event_id, actor, target)
    if role != TeamRole.OWNER:
        await _protect_last_owner(session, member)
    member.role = role
    await session.commit()
    return TeamMember.model_validate(member)


async def remove_member(
    session: AsyncSession, event_id: uuid.UUID, actor: uuid.UUID, target: uuid.UUID
) -> None:
    member = await _member_for_change(session, event_id, actor, target)
    await _protect_last_owner(session, member)
    await session.delete(member)
    await session.commit()
