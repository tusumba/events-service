"""Фото мероприятий и секций: хранилище на диске, проверка файла, адрес фото (#18098, #18103)."""

import asyncio
import uuid
from io import BytesIO
from pathlib import Path
from typing import Annotated, Literal, Protocol, overload

from fastapi import Depends, Request, UploadFile
from PIL import Image, ImageSequence
from tusumba_common import ApiError

MAX_SIZE = 5 * 1024 * 1024
MEDIA_TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}

FILE_INVALID = (422, "file_invalid", "Файл не соответствует требованиям.")
PHOTO_NOT_FOUND = (404, "photo_not_found", "Фото не найдено.")

Owner = Literal["events", "clubs"]


class PhotoStorage(Protocol):
    """Где лежат файлы фото. Путь - строка вида events/{id}/{имя}.jpg, её хранит база."""

    async def save(self, path: str, content: bytes) -> None: ...

    async def read(self, path: str) -> bytes | None: ...

    async def delete(self, path: str) -> None: ...


class DiskPhotoStorage:
    """Файлы в каталоге на диске сервера (PHOTOS_DIR)."""

    def __init__(self, root: Path) -> None:
        self._root = root

    async def save(self, path: str, content: bytes) -> None:
        await asyncio.to_thread(self._write, self._root / path, content)

    async def read(self, path: str) -> bytes | None:
        try:
            return await asyncio.to_thread((self._root / path).read_bytes)
        except FileNotFoundError:
            return None

    async def delete(self, path: str) -> None:
        await asyncio.to_thread((self._root / path).unlink, missing_ok=True)

    @staticmethod
    def _write(file: Path, content: bytes) -> None:
        # Сначала во временный файл: оборванная запись не оставит битое фото под рабочим именем.
        file.parent.mkdir(parents=True, exist_ok=True)
        partial = file.with_name(file.name + ".part")
        partial.write_bytes(content)
        partial.replace(file)


def get_photo_storage(request: Request) -> PhotoStorage:
    storage: PhotoStorage = request.app.state.photo_storage
    return storage


Photos = Annotated[PhotoStorage, Depends(get_photo_storage)]


def _decoded_extension(content: bytes) -> str:
    extensions = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
    try:
        with Image.open(BytesIO(content), formats=list(extensions)) as image:
            if image.format is None:
                raise ApiError(*FILE_INVALID)
            extension = extensions[image.format]
            image.verify()
        # После verify() Pillow требует заново открыть файл для чтения пикселей.
        with Image.open(BytesIO(content), formats=list(extensions)) as image:
            for frame in ImageSequence.Iterator(image):
                frame.load()
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError) as exc:
        raise ApiError(*FILE_INVALID) from exc
    return extension


async def read_photo(file: UploadFile) -> tuple[bytes, str]:
    """Содержимое и расширение файла. Не JPEG, PNG или WEBP либо больше 5 МБ - 422."""
    content = await file.read(MAX_SIZE + 1)
    if len(content) > MAX_SIZE:
        raise ApiError(*FILE_INVALID)
    return content, await asyncio.to_thread(_decoded_extension, content)


def new_photo_path(owner: Owner, object_id: uuid.UUID, extension: str) -> str:
    # Новое имя на каждую загрузку: старые версии секции ссылаются на свои файлы.
    return f"{owner}/{object_id}/{uuid.uuid4().hex}{extension}"


@overload
def photo_url(owner: Owner, object_id: uuid.UUID, path: str) -> str: ...


@overload
def photo_url(owner: Owner, object_id: uuid.UUID, path: str | None) -> str | None: ...


def photo_url(owner: Owner, object_id: uuid.UUID, path: str | None) -> str | None:
    """Адрес фото через шлюз; v меняется вместе с файлом, чтобы клиент не показал старое из кеша."""
    if path is None:
        return None
    return f"/v1/{owner}/{object_id}/photo?v={Path(path).stem}"


def version_photo_url(club_id: uuid.UUID, version_id: uuid.UUID, path: str | None) -> str | None:
    """Адрес фото конкретной версии секции. Файл версии не меняется, поэтому v не нужен."""
    if path is None:
        return None
    return f"/v1/clubs/{club_id}/versions/{version_id}/photo"


def media_type(path: str) -> str:
    return MEDIA_TYPES[Path(path).suffix]
