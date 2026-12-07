"""Приглашения в команды мероприятий.

Revision ID: 58eeef347693
Revises: b6e29c41f823
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.models import SCHEMA

revision: str = "58eeef347693"
down_revision: str | None = "b6e29c41f823"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

invitation_status = postgresql.ENUM(
    "pending",
    "accepted",
    "declined",
    name="team_invitation_status",
    schema=SCHEMA,
    create_type=False,
)
team_role = postgresql.ENUM(
    "owner", "admin", "editor", "scanner", name="team_role", schema=SCHEMA, create_type=False
)


def upgrade() -> None:
    invitation_status.create(op.get_bind())
    op.create_table(
        "team_invitations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("invitee_user_id", sa.Uuid(), nullable=False),
        sa.Column("invitee_email", sa.String(254), nullable=True),
        sa.Column("role", team_role, nullable=False),
        sa.Column("status", invitation_status, nullable=False, server_default="pending"),
        sa.Column("invited_by", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["event_id"], [f"{SCHEMA}.events.id"], name=op.f("fk_team_invitations_event_id_events")
        ),
        sa.CheckConstraint(
            "role IN ('owner', 'admin', 'editor')", name=op.f("ck_team_invitations_assignable_role")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_team_invitations")),
        schema=SCHEMA,
    )
    op.create_index(
        "uq_team_invitations_pending_event_invitee",
        "team_invitations",
        ["event_id", "invitee_user_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "ix_team_invitations_pending_invitee_created_at",
        "team_invitations",
        ["invitee_user_id", "created_at", "id"],
        schema=SCHEMA,
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    op.drop_table("team_invitations", schema=SCHEMA)
    invitation_status.drop(op.get_bind())
