import uuid
from datetime import datetime
from email.errors import HeaderParseError
from email.headerregistry import Address
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator, model_validator

from app.models import InvitationStatus, TeamInvitation, TeamRole

AssignableTeamRole = Literal["owner", "admin", "editor"]


class TeamInvitationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: uuid.UUID | None = None
    email: (
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
            ),
        ]
        | None
    ) = None
    role: AssignableTeamRole

    @field_validator("email")
    @classmethod
    def validate_mailbox(cls, email: str | None) -> str | None:
        if email is not None:
            try:
                Address(addr_spec=email)
            except (HeaderParseError, ValueError) as exc:
                raise ValueError("Некорректный email.") from exc
        return email

    @model_validator(mode="after")
    def require_one_address(self) -> Self:
        present = self.model_fields_set & {"user_id", "email"}
        if len(present) != 1 or (self.user_id is None and self.email is None):
            raise ValueError("Укажите либо пользователя, либо email.")
        return self


class TeamMemberUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: AssignableTeamRole


class TeamMember(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    event_id: uuid.UUID
    user_id: uuid.UUID
    role: TeamRole
    added_at: datetime


class TeamInvitationOut(BaseModel):
    id: uuid.UUID
    event_id: uuid.UUID
    event_title: str
    invitee_user_id: uuid.UUID | None
    invitee_email: str | None
    role: TeamRole
    status: InvitationStatus
    invited_by: uuid.UUID

    @classmethod
    def from_invitation(cls, invitation: TeamInvitation, title: str) -> "TeamInvitationOut":
        return cls(
            id=invitation.id,
            event_id=invitation.event_id,
            event_title=title,
            invitee_user_id=invitation.invitee_user_id,
            invitee_email=invitation.invitee_email,
            role=invitation.role,
            status=invitation.status,
            invited_by=invitation.invited_by,
        )


class TeamInvitationPage(BaseModel):
    items: list[TeamInvitationOut]
    total: int
    page: int
    size: int


class Team(BaseModel):
    event_id: uuid.UUID
    members: list[TeamMember]
    invitations: list[TeamInvitationOut]
