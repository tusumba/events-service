from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from tusumba_contracts import BaseEvent, ComplaintResolved, EventEnvelope

from app.models import Club, ClubStatus, Event, LifecycleStatus


async def handle_complaint_resolved(
    session: AsyncSession, envelope: EventEnvelope[BaseEvent]
) -> None:
    decision = envelope.payload
    if not isinstance(decision, ComplaintResolved) or decision.decision != "confirmed":
        return

    # Версия в жалобе фиксирует текст на момент подачи. Решение применяется ко всему объекту.
    if decision.target_type == "event":
        await session.execute(
            update(Event)
            .where(Event.id == decision.target_id, Event.lifecycle_status == LifecycleStatus.ACTIVE)
            .values(
                lifecycle_status=LifecycleStatus.DELETED,
                deletion_reason=decision.moderator_comment or "Подтверждена жалоба на мероприятие",
                deleted_by=decision.processed_by,
                deleted_at=decision.processed_at,
            )
        )
    else:
        await session.execute(
            update(Club)
            .where(Club.id == decision.target_id, Club.status == ClubStatus.PUBLISHED)
            .values(status=ClubStatus.BLOCKED)
        )
