import asyncio
import uuid
from datetime import UTC, datetime
from typing import Literal

import httpx2
import pytest
from fastapi import FastAPI
from faststream.rabbit import RabbitBroker
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tusumba_contracts import ComplaintResolved

from app.consumers import register_consumers
from app.events import EVENT_EXCHANGE
from app.models import (
    Club,
    ClubStatus,
    ClubVersion,
    Event,
    EventVersion,
    LifecycleStatus,
    ProcessedEvent,
)
from app.services.events import today_in_novosibirsk
from tests.clubs_factory import add_club
from tests.clubs_factory import add_version as add_club_version
from tests.events_factory import TODAY, add_event
from tests.events_factory import add_version as add_event_version


@pytest.mark.parametrize("target_type", ["event", "club"])
async def test_complaint_decisions_update_public_visibility(
    app: FastAPI,
    client: httpx2.AsyncClient,
    committed_sessions: async_sessionmaker[AsyncSession],
    rabbitmq_url: str,
    target_type: Literal["event", "club"],
) -> None:
    app.dependency_overrides[today_in_novosibirsk] = lambda: TODAY
    async with committed_sessions.begin() as session:
        club = await add_club(session, "Секция организатора")
        event = await add_event(session, club_id=club.id)
        if target_type == "event":
            target_id, other_id = event.id, club.id
            reported_version_id = event.current_version_id
            await add_event_version(session, event, "Новое название мероприятия")
            catalog, other_catalog = "/v1/events", "/v1/clubs"
        else:
            target_id, other_id = club.id, event.id
            reported_version_id = club.current_version_id
            await add_club_version(session, club, "Новое название секции")
            catalog, other_catalog = "/v1/clubs", "/v1/events"

    moderator_id = uuid.uuid4()
    processed_at = datetime.now(UTC)
    processed_ids: list[uuid.UUID] = []
    broker = RabbitBroker(rabbitmq_url)
    register_consumers(broker, committed_sessions)

    async def publish(decision: Literal["confirmed", "rejected"]) -> None:
        payload = ComplaintResolved(
            complaint_id=uuid.uuid4(),
            target_type=target_type,
            target_id=target_id,
            target_version_id=reported_version_id,
            author_user_id=uuid.uuid4(),
            decision=decision,
            moderator_comment="Нарушение правил" if decision == "confirmed" else None,
            processed_by=moderator_id,
            processed_at=processed_at,
        )
        envelope = payload.envelope()
        processed_ids.append(envelope.event_id)
        await broker.publish(
            envelope.model_dump(mode="json"),
            exchange=EVENT_EXCHANGE,
            routing_key=ComplaintResolved.routing_key,
            mandatory=True,
        )
        async with asyncio.timeout(10):
            while True:
                async with committed_sessions() as session:
                    if await session.get(ProcessedEvent, envelope.event_id) is not None:
                        return
                await asyncio.sleep(0.05)

    try:
        await broker.start()
        detail_path = f"{catalog}/{target_id}"
        before = await client.get(detail_path)
        assert before.status_code == 200
        initial_catalog = await client.get(catalog)
        assert [item["id"] for item in initial_catalog.json()["items"]] == [str(target_id)]

        await publish("rejected")
        after_rejection = await client.get(detail_path)
        assert after_rejection.status_code == 200
        assert after_rejection.json() == before.json()
        assert (await client.get(catalog)).json() == initial_catalog.json()

        await publish("confirmed")
        assert (await client.get(detail_path)).status_code == 404
        assert (await client.get(catalog)).json()["items"] == []
        assert (await client.get(f"{other_catalog}/{other_id}")).status_code == 200

        await publish("rejected")
        assert (await client.get(detail_path)).status_code == 404
        async with committed_sessions() as session:
            if target_type == "event":
                stored_event = await session.get_one(Event, event.id)
                assert stored_event.lifecycle_status == LifecycleStatus.DELETED
                assert stored_event.deleted_by == moderator_id
                assert stored_event.deleted_at == processed_at
                assert stored_event.deletion_reason == "Нарушение правил"
                assert stored_event.status == event.status
                assert await session.get(EventVersion, reported_version_id) is not None
            else:
                assert (await session.get_one(Club, club.id)).status == ClubStatus.BLOCKED
                assert await session.get(ClubVersion, reported_version_id) is not None
    finally:
        await broker.stop()
        async with committed_sessions.begin() as session:
            await session.execute(delete(EventVersion).where(EventVersion.event_id == event.id))
            await session.execute(delete(Event).where(Event.id == event.id))
            await session.execute(delete(ClubVersion).where(ClubVersion.club_id == club.id))
            await session.execute(delete(Club).where(Club.id == club.id))
            await session.execute(
                delete(ProcessedEvent).where(ProcessedEvent.event_id.in_(processed_ids))
            )
