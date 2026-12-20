from typing import Annotated

from fastapi import APIRouter, Depends, Path
from tusumba_common import CurrentUser, get_current_user

from app.api.v1.clubs import parse_uuid
from app.clients.ticketing import Ticketing
from app.db import Session
from app.schemas.stats import ClubStats
from app.services.clubs import club_not_found
from app.services.editing import user_id
from app.services.stats import club_stats

router = APIRouter(tags=["stats"])


@router.get("/clubs/{id}/stats", operation_id="getClubStats", summary="Статистика секции")
async def get_club_stats(
    id: Annotated[str, Path(json_schema_extra={"format": "uuid"})],
    session: Session,
    ticketing: Ticketing,
    user: Annotated[CurrentUser, Depends(get_current_user)],
) -> ClubStats:
    # id не UUID - такой секции нет: 404, как у GET /v1/clubs/{id}.
    club_id = parse_uuid(id)
    if club_id is None:
        raise club_not_found()
    return await club_stats(session, ticketing, club_id, user_id(user))
