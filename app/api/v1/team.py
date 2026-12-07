import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from tusumba_common import CurrentUser, get_current_user

from app.db import Session
from app.models import TeamRole
from app.schemas.team import (
    Team,
    TeamInvitationCreate,
    TeamInvitationOut,
    TeamInvitationPage,
    TeamMember,
    TeamMemberUpdate,
)
from app.services import team
from app.services.editing import user_id

router = APIRouter(tags=["team"])

User = Annotated[CurrentUser, Depends(get_current_user)]
EventId = Annotated[uuid.UUID, Path(alias="id")]
MemberId = Annotated[uuid.UUID, Path(alias="userId")]
InvitationId = Annotated[uuid.UUID, Path(alias="id")]


@router.get("/events/{id}/team", operation_id="getEventTeam")
async def get_team(session: Session, user: User, event_id: EventId) -> Team:
    return await team.get_team(session, event_id, user_id(user))


@router.post("/events/{id}/team/invitations", operation_id="inviteToTeam", status_code=201)
async def create_invitation(
    session: Session, user: User, event_id: EventId, body: TeamInvitationCreate
) -> TeamInvitationOut:
    return await team.create_invitation(session, event_id, user_id(user), body)


@router.patch("/events/{id}/team/{userId}", operation_id="updateTeamMember")
async def update_member(
    session: Session, user: User, event_id: EventId, member_id: MemberId, body: TeamMemberUpdate
) -> TeamMember:
    return await team.update_member(
        session, event_id, user_id(user), member_id, TeamRole(body.role)
    )


@router.delete("/events/{id}/team/{userId}", operation_id="removeTeamMember", status_code=204)
async def remove_member(
    session: Session, user: User, event_id: EventId, member_id: MemberId
) -> None:
    await team.remove_member(session, event_id, user_id(user), member_id)


@router.get("/team-invitations", operation_id="listMyTeamInvitations")
async def list_invitations(
    session: Session,
    user: User,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> TeamInvitationPage:
    return await team.list_invitations(session, user_id(user), page, size)


@router.post("/team-invitations/{id}/accept", operation_id="acceptTeamInvitation")
async def accept_invitation(
    session: Session, user: User, invitation_id: InvitationId
) -> TeamMember:
    return await team.accept_invitation(session, invitation_id, user_id(user))


@router.post(
    "/team-invitations/{id}/decline", operation_id="declineTeamInvitation", status_code=204
)
async def decline_invitation(session: Session, user: User, invitation_id: InvitationId) -> None:
    await team.decline_invitation(session, invitation_id, user_id(user))
