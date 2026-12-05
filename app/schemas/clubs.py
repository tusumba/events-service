from typing import Annotated

from pydantic import AfterValidator, ConfigDict, StringConstraints, with_config
from typing_extensions import TypedDict


@with_config(ConfigDict(extra="forbid", json_schema_extra={"minProperties": 1}))
class ClubUpdate(TypedDict, total=False):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    description: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
    ]
    meeting_place: Annotated[str, StringConstraints(max_length=500)]
    schedule: Annotated[str, StringConstraints(max_length=1000)]
    contacts: dict[str, str]


def _require_changes(body: ClubUpdate) -> ClubUpdate:
    if not body:
        raise ValueError("Укажите, что изменить.")
    return body


ClubUpdateBody = Annotated[ClubUpdate, AfterValidator(_require_changes)]
