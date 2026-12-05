import uuid

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from tusumba_common import ApiError

from app.models import ClubVersion
from app.repositories.clubs import is_club_admin, lock_published_club
from app.schemas.clubs import ClubUpdate


def club_not_found() -> ApiError:
    return ApiError(404, "club_not_found", "Секция недоступна.")


async def update_club(
    session: AsyncSession, club_id: uuid.UUID, editor: uuid.UUID | None, body: ClubUpdate
) -> ClubVersion:
    try:
        club = await lock_published_club(session, club_id)
        if club is None:
            raise club_not_found()
        if editor is None or not await is_club_admin(session, club_id, editor):
            raise ApiError(403, "forbidden", "У вас нет прав на редактирование секции.")

        # Читаем указатель после получения блокировки, чтобы учесть параллельное сохранение.
        current = await session.get_one(ClubVersion, club.current_version_id)
        version = ClubVersion(
            id=uuid.uuid4(),
            club_id=club.id,
            version_no=current.version_no + 1,
            name=body.get("name", current.name),
            description=body.get("description", current.description),
            meeting_place=body.get("meeting_place", current.meeting_place),
            schedule=body.get("schedule", current.schedule),
            contacts=dict(body.get("contacts", current.contacts)),
            photo_path=current.photo_path,
            edited_by=editor,
        )
        session.add(version)
        club.current_version_id = version.id
        await session.commit()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise ApiError(503, "service_unavailable", "Не удалось сохранить изменения.") from exc
    return version
