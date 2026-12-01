import datetime as dt
import uuid
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StringConstraints,
    model_serializer,
    model_validator,
)

from app.models import EventStatus, TeamRole


class OmitEmptyModel(BaseModel):
    """Поля из omit_if_none в OpenAPI необязательные, но не nullable: при None их нет в ответе."""

    omit_if_none: ClassVar[tuple[str, ...]] = ()

    @model_serializer(mode="wrap")
    def _omit_empty(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        for name in self.omit_if_none:
            if data.get(name) is None:
                data.pop(name, None)
        return data


class Money(BaseModel):
    amount: int
    currency: Literal["RUB"] = "RUB"


class EventCard(OmitEmptyModel):
    omit_if_none: ClassVar[tuple[str, ...]] = ("price",)

    id: uuid.UUID
    title: str
    date: dt.date
    place_address: str
    is_free: bool
    price: Money | None = None
    status: EventStatus
    club_id: uuid.UUID | None
    photo_url: str | None


class EventCardPage(BaseModel):
    items: list[EventCard]
    total: int
    page: int
    size: int


class Organizer(OmitEmptyModel):
    omit_if_none: ClassVar[tuple[str, ...]] = ("user_id", "club_id", "club_name")

    type: Literal["user", "club"]
    user_id: uuid.UUID | None = None
    club_id: uuid.UUID | None = None
    club_name: str | None = None


class EventDetail(EventCard):
    omit_if_none: ClassVar[tuple[str, ...]] = ("price", "my_role")

    description: str
    organizer: Organizer
    current_version_id: uuid.UUID
    version_no: int
    my_role: TeamRole | None = None


class UpdateMoney(Money):
    amount: Annotated[int, Field(gt=0, le=999999999999)]


class EventUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
    ] | None = None
    description: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
    ] | None = None
    date: dt.date | None = None
    place_address: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ] | None = None
    is_free: bool | None = None
    price: UpdateMoney | None = None
    status: EventStatus | None = None

    @model_validator(mode="after")
    def validate_patch(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Укажите, что изменить.")
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"Поле {name} обязательно.")
        if self.is_free is True and self.price is not None:
            raise ValueError("У бесплатного мероприятия не должно быть цены.")
        return self


class EventVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event_id: uuid.UUID
    version_no: int
    title: str
    description: str
    edited_by: uuid.UUID
    created_at: dt.datetime


class EventVersionPage(BaseModel):
    items: list[EventVersionOut]
    total: int
    page: int
    size: int
