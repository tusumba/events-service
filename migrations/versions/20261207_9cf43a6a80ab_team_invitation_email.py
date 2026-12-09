"""Приглашения в команду по email.

Revision ID: 9cf43a6a80ab
Revises: 58eeef347693
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.models import SCHEMA

revision: str = "9cf43a6a80ab"
down_revision: str | None = "58eeef347693"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("team_invitations", "invitee_user_id", nullable=True, schema=SCHEMA)
    op.create_check_constraint(
        op.f("ck_team_invitations_one_recipient"),
        "team_invitations",
        "(invitee_user_id IS NOT NULL) <> (invitee_email IS NOT NULL)",
        schema=SCHEMA,
    )
    op.create_index(
        "uq_team_invitations_pending_event_email",
        "team_invitations",
        ["event_id", sa.text("lower(invitee_email)")],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("status = 'pending' AND invitee_email IS NOT NULL"),
    )


def downgrade() -> None:
    # PostgreSQL отклонит downgrade, пока есть приглашения только с email.
    op.alter_column("team_invitations", "invitee_user_id", nullable=False, schema=SCHEMA)
    op.drop_index(
        "uq_team_invitations_pending_event_email", table_name="team_invitations", schema=SCHEMA
    )
    op.drop_constraint(
        op.f("ck_team_invitations_one_recipient"), "team_invitations", type_="check", schema=SCHEMA
    )
