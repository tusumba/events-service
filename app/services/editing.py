import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from tusumba_common import ApiError, CurrentUser
from tusumba_contracts import EventUpdated

from app.events import enqueue_event
from app.models import EventVersion, TeamRole
from app.repositories.events import EventRepository
from app.schemas.events import EventDetail, EventUpdate, EventVersionOut, EventVersionPage
from app.services.events import get_event

EDIT_ROLES = frozenset({TeamRole.OWNER, TeamRole.ADMIN, TeamRole.EDITOR})


def user_id(user: CurrentUser) -> uuid.UUID:
    try:
        return uuid.UUID(user.id)
    except ValueError as exc:
        raise ApiError(403, "forbidden", "Недостаточно прав.") from exc


def invalid(message: str) -> ApiError:
    return ApiError(422, "validation_error", message)


async def update_event(
    session: AsyncSession,
    event_id: uuid.UUID,
    user: CurrentUser,
    body: EventUpdate,
    today: dt.date,
) -> EventDetail:
    repository = EventRepository(session)
    event = await repository.lock(event_id)
    if event is None:
        raise ApiError(404, "event_not_found", "Мероприятие недоступно.")
    editor = user_id(user)
    if await repository.member_role(event_id, editor) not in EDIT_ROLES:
        raise ApiError(
            403, "forbidden", "У вас нет прав на редактирование мероприятия."
        )
    if event.date < today:
        raise ApiError(
            403, "forbidden", "Прошедшее мероприятие нельзя редактировать."
        )
    if body.date is not None and body.date < today:
        raise invalid("Дата мероприятия не может быть в прошлом.")
    current = await session.get(EventVersion, event.current_version_id)
    if current is None:
        raise RuntimeError("Event has no current version")

    values: dict[str, Any] = {}
    for name in ("date", "status", "place_address"):
        if name in body.model_fields_set and getattr(body, name) != getattr(event, name):
            values[name] = getattr(body, name)
    if "place_address" in values:
        values.update(latitude=None, longitude=None)

    is_free = body.is_free if body.is_free is not None else event.is_free
    if body.price is not None and body.is_free is None:
        is_free = False
    price = event.price
    if body.price is not None:
        price = Decimal(body.price.amount) / 100
    if is_free:
        price = None
    elif price is None or price <= 0:
        raise invalid(
            "Укажите цену или отметьте мероприятие бесплатным."
        )
    if is_free != event.is_free:
        values["is_free"] = is_free
    if price != event.price:
        values["price"] = price

    title = body.title if body.title is not None else current.title
    description = body.description if body.description is not None else current.description
    changed = [
        name
        for name, value in (("title", title), ("description", description))
        if value != getattr(current, name)
    ]
    for name, value in values.items():
        setattr(event, name, value)
    if changed:
        version = EventVersion(
            id=uuid.uuid4(),
            event_id=event.id,
            version_no=await repository.last_version_no(event.id) + 1,
            title=title,
            description=description,
            edited_by=editor,
            changed_fields=sorted(changed),
        )
        session.add(version)
        await session.flush()
        event.current_version_id = version.id
    if changed or values:
        fields = sorted(set(changed) | (values.keys() - {"latitude", "longitude"}))
        # Build the notification using the fields of the installed broker contract.
        payload = {
            "event_id": event.id,
            "current_version_id": event.current_version_id,
            "edited_by": editor,
            "changed_fields": fields,
            "title": title,
            "description": description,
            "date": event.date,
            "place_address": event.place_address,
            "is_free": event.is_free,
            "price": (
                None if event.price is None else
                {"amount": int(event.price * 100), "currency": "RUB"}
            ),
            "status": event.status.value,
            "club_id": event.club_id,
            "created_by_user_id": event.created_by_user_id,
        }
        enqueue_event(
            session,
            EventUpdated.model_validate(
                {
                    name: value
                    for name, value in payload.items()
                    if name in EventUpdated.model_fields
                }
            ),
        )
    try:
        await session.commit()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise ApiError(503, "service_unavailable", "Не удалось сохранить изменения.") from exc
    return await get_event(session, event_id, user)


async def list_versions(
    session: AsyncSession, event_id: uuid.UUID, user: CurrentUser, page: int, size: int
) -> EventVersionPage:
    repository = EventRepository(session)
    if await repository.get(event_id) is None:
        raise ApiError(404, "event_not_found", "Мероприятие недоступно.")
    role = await repository.member_role(event_id, user_id(user))
    if "moderator" not in user.roles and role is None:
        raise ApiError(403, "forbidden", "Недостаточно прав.")
    rows, total = await repository.versions(event_id, (page - 1) * size, size)
    return EventVersionPage(
        items=[EventVersionOut.model_validate(row) for row in rows],
        total=total,
        page=page,
        size=size,
    )
