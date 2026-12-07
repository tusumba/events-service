import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class TeamRole(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    EDITOR = "editor"
    SCANNER = "scanner"


class InvitationStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    DECLINED = "declined"


class EventTeamMember(Base):
    """Участник команды мероприятия и его роль (OpenAPI Events, TeamRole)."""

    __tablename__ = "event_team_members"

    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    role: Mapped[TeamRole] = mapped_column(
        Enum(TeamRole, name="team_role", values_callable=lambda e: [m.value for m in e])
    )
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TeamInvitation(Base):
    __tablename__ = "team_invitations"
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'admin', 'editor')", name="assignable_role"),
        CheckConstraint(
            "(invitee_user_id IS NOT NULL) <> (invitee_email IS NOT NULL)", name="one_recipient"
        ),
        Index(
            "uq_team_invitations_pending_event_invitee",
            "event_id",
            "invitee_user_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index(
            "uq_team_invitations_pending_event_email",
            "event_id",
            func.lower(text("invitee_email")).label("lower_email"),
            unique=True,
            postgresql_where=text("status = 'pending' AND invitee_email IS NOT NULL"),
        ),
        Index(
            "ix_team_invitations_pending_invitee_created_at",
            "invitee_user_id",
            "created_at",
            "id",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id"))
    invitee_user_id: Mapped[uuid.UUID | None]
    invitee_email: Mapped[str | None] = mapped_column(String(254))
    role: Mapped[TeamRole] = mapped_column(
        Enum(TeamRole, name="team_role", values_callable=lambda e: [m.value for m in e])
    )
    status: Mapped[InvitationStatus] = mapped_column(
        Enum(
            InvitationStatus,
            name="team_invitation_status",
            values_callable=lambda e: [m.value for m in e],
        ),
        server_default=InvitationStatus.PENDING.value,
    )
    invited_by: Mapped[uuid.UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
