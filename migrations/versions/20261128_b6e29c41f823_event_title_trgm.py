"""поиск мероприятий по части названия: pg_trgm и GIN

Revision ID: b6e29c41f823
Revises: ea805022ba54
Create Date: 2026-11-28
"""

from collections.abc import Sequence

from alembic import op

from app.models import SCHEMA

revision: str = "b6e29c41f823"
down_revision: str | None = "ea805022ba54"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Расширение может уже использоваться другими сервисами.
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.create_index(
        "ix_event_versions_title_trgm",
        "event_versions",
        ["title"],
        schema=SCHEMA,
        postgresql_using="gin",
        postgresql_ops={"title": "gin_trgm_ops"},
    )


def downgrade() -> None:
    op.drop_index("ix_event_versions_title_trgm", table_name="event_versions", schema=SCHEMA)
