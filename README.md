# events-service

Сервис **Events & Clubs** системы Tusumba: каталог и поиск мероприятий и клубов, страницы мероприятий и клубов, версии текстов, команда мероприятия и роли.

**Ответственный:** Михаил Коротков (задача #18891, OpenAPI делается вместе с Глебом Эстраихом).

## Что делает

- каталог мероприятий с сортировкой по дате, поиском по названию (`pg_trgm`) и фильтрами;
- каталог клубов и страница клуба;
- редактирование мероприятий и страниц клубов: каждое изменение создаёт новую версию текста (`event_versions`, `club_versions`), жалоба ссылается на конкретную версию;
- команда мероприятия и роли (владелец, администратор, редактор, контролёр), приглашения в команду;
- единственный источник правды о правах: остальные сервисы спрашивают роль пользователя у этого сервиса;
- создание мероприятия или клуба после одобрения заявки (событие `ApplicationApproved` от Moderation);
- загрузка фото на диск сервера через интерфейс `PhotoStorage`.

База данных `events_db`: `events`, `event_versions`, `clubs`, `club_versions`, `club_admins`, `event_team_members`, `team_invitations`.

## API

Внешний: `GET /v1/events`, `GET /v1/events/{id}`, `GET /v1/clubs`, `GET /v1/clubs/{id}`, `PATCH /v1/events/{id}`, `PATCH /v1/clubs/{id}`, `PUT`, `GET` и `DELETE /v1/events/{id}/photo` и `/v1/clubs/{id}/photo`, `GET /v1/events/{id}/team`, `POST /v1/events/{id}/team/invitations`, `POST /v1/team-invitations/{id}/accept`, `PATCH` и `DELETE /v1/events/{id}/team/{userId}`, `GET /v1/events/{id}/versions`, `GET /v1/clubs/{id}/versions/{versionId}/photo`, `GET /v1/clubs/{id}/stats`.

Внутренний: `GET /internal/events/{id}/permissions`, `GET /internal/clubs/{id}/permissions`, `GET /internal/events/{id}/versions/{versionId}`, `GET /internal/clubs/{id}/versions/{versionId}`.

События в брокер: `EventPublished`, `EventUpdated`. Потребляет `ApplicationApproved` и `ComplaintResolved`.

Вызывает: `ticketing-service` (`GET /internal/events/stats` - участники и продажи для статистики секции).

Закрывает требования: #18091, #18093, #18098, #18103, #18105, #18110, #18111, #18112, #18113, каталог и поиск клубов (#18626, #18627).

## Стек

Python 3.12, FastAPI, SQLAlchemy 2 (async), Alembic, PostgreSQL 16 (расширение `pg_trgm`), RabbitMQ (FastStream).

## Что уже сделано

- таблицы `events` и `event_versions` в схеме PostgreSQL `events` (миграция Alembic);
- таблица `event_team_members` и `GET /internal/events/{id}/permissions?user_id=` - роль пользователя в команде мероприятия (`owner`, `admin`, `editor`, `scanner`; `is_member = false`, если его нет в команде), 404 `event_not_found` для несуществующего и удалённого мероприятия; клиент с кешем Redis - `PermissionsClient` в tusumba-common (#19039);
- фото мероприятия и секции (#19424): `PUT`, `GET` и `DELETE /v1/events/{id}/photo` и `/v1/clubs/{id}/photo`. Принимаются JPEG, PNG и WEBP до 5 МБ, тип определяется по содержимому файла, иначе 422 `file_invalid`. Фото мероприятия меняют владелец, администратор и редактор, фото секции - её администратор, остальные получают 403. Новое фото секции создаёт новую версию `club_versions`, файлы прежних версий не удаляются. Без фото `photo_url` равен null и клиент показывает стандартную обложку. Файлы лежат в каталоге `PHOTOS_DIR` (по умолчанию `photos`, в контейнере - том `/app/photos`). Фото конкретной версии секции, в том числе прежней, - `GET /v1/clubs/{id}/versions/{versionId}/photo` для модератора и администратора секции: по этому адресу из `photo_url` версии в `/internal/clubs/{id}/versions/{versionId}` модератор видит фото на момент жалобы (#19742);
- `GET /v1/events/{id}/team`, `PATCH` и `DELETE /v1/events/{id}/team/{userId}` - состав команды и ожидающие приглашения, назначение ролей и удаление участников владельцем. Блокировка мероприятия защищает последнего владельца при параллельных изменениях. Назначаемые роли - `owner`, `admin`, `editor`;
- `POST /v1/events/{id}/team/invitations` - приглашение по `user_id` из поиска Identity или на указанный email. Приглашение и `TeamInvitationSent` сохраняются одной транзакцией. Отправка письма требует подписки Notifications на `events.team_invitation.sent` и настроенного SMTP;
- `GET /v1/team-invitations`, `POST /v1/team-invitations/{id}/accept` и `/decline` - просмотр входящих приглашений, принятие и отклонение адресатом. Принятие атомарно меняет статус приглашения и добавляет участника. Внутренний API прав читает изменения из БД сразу после фиксации, межсервисный контракт допускает кеширование у потребителей на 30–60 секунд;
- `GET /v1/events` - каталог: опубликованные мероприятия с сегодняшней даты (по Новосибирску), ближайшие выше, пагинация `page` и `size`.
- фильтры каталога: тип `is_free`, даты `date_from` и `date_to`, часть адреса `place`, статусы подтверждения `status` (можно несколько); применяются вместе и с пагинацией.
- `GET /v1/events/{id}` - страница мероприятия: текущая версия текста, дата, место, цена, организатор (секция или пользователь), `my_role` для участника команды; 404 `event_not_found` для несуществующего и удалённого мероприятия.
- приём `ApplicationApproved` из RabbitMQ (очередь `events.applications`): мероприятие и первая версия текста создаются из данных заявки, автор становится владельцем (`owner`), в outbox записывается `EventPublished`; повторное событие не создаёт дубль (#19044). Заявки на страницы секций - в #19047.
- приём `ComplaintResolved` из RabbitMQ (очередь `events.complaints`, ключ `moderation.complaint.resolved`). При подтверждении жалобы мероприятие скрывается через `lifecycle_status=deleted`, секция получает `status=blocked`. Объект исчезает из каталога, публичная страница возвращает 404, версии сохраняются. Отклонение жалобы сохраняет состояние объекта (#19706).
- `GET /internal/clubs/{id}/permissions?user_id=` - является ли пользователь администратором секции (`club_admins`), 404 `club_not_found` для несуществующей и заблокированной секции; Moderation проверяет так заявку от имени секции (#19427).
- `PATCH /v1/clubs/{id}` - администратор секции сохраняет название, описание, место и расписание встреч, контакты. Каждое сохранение создаёт версию страницы с идентификатором редактора и публикует её в той же транзакции (#18103).
- `GET /v1/clubs/{id}/stats` - статистика секции для её администратора (#18105, #19707): мероприятия секции (кроме удалённых, новые выше), участники по каждому и итог, для платных - проданные билеты и выручка в копейках. Участников и продажи сервис берёт у Ticketing одним запросом `GET /internal/events/stats` (по 100 мероприятий), адрес - `TICKETING_URL` (по умолчанию `http://ticketing:8000`). Если Ticketing не ответил, мероприятия возвращаются без участников и продаж с `partial = true`. У секции только с бесплатными мероприятиями итогов продаж нет, у секции без мероприятий - нулевая сводка. Не администратор получает 403 «У вас нет прав на просмотр статистики секции.», заблокированная или несуществующая секция - 404.

Поиск по названию и фильтр по секции `club_id`, название секции-организатора на странице мероприятия, секции, управление командой и остальное API из OpenAPI - в следующих задачах.

## Запуск

Сервис создан из [service-template](https://github.com/tusumba/service-template).

```bash
uv sync
cp .env.example .env
uv run python -m tusumba_common.testing dev-keys
docker compose up -d postgres rabbitmq
uv run alembic upgrade head
uv run --env-file .env uvicorn app.main:create_app --factory --reload
```

## События

Доставка событий - из service-template (#19053), `app/events.py`:

- `enqueue_event(session, event)` записывает событие в `outbox_messages` в той же транзакции, что и изменение данных.
  APScheduler раз в `OUTBOX_POLL_SECONDS` (по умолчанию 1 с) отправляет ожидающие записи в RabbitMQ.
  Если RabbitMQ возвращает событие из-за отсутствия привязанной очереди, оно остаётся в Outbox для следующего прохода. Остальные маршруты обрабатываются в текущем проходе.
- `subscribe_event(...)` подписывает обработчик на очередь; его изменения и id события в `processed_events`
  фиксируются одной транзакцией, повтор с тем же `event_id` пропускается, при ошибке сообщение возвращается в очередь.

Подписки сервиса - `app/consumers/__init__.py`. Нужна переменная `RABBITMQ_URL`, например `amqp://guest:guest@localhost:5672/`.
Тесты поднимают RabbitMQ через testcontainers (или берут `TEST_RABBITMQ_URL`).

## Проверки

```bash
uv run ruff format .
uv run ruff check .
uv run mypy app tests migrations
uv run pytest
```

## Документация

- [OpenAPI v1](docs/openapi.yaml) - API разделов «Каталог и поиск», «Мероприятия и секции», статистика секции и внутренние вызовы архитектуры.

Wiki проекта: https://ai.nsu.ru/projects/tusumba/wiki/Архитектура. Контракт API: OpenAPI v1 (#18891). Задачи ведутся в Redmine: https://ai.nsu.ru/projects/tusumba. Issues и Wiki GitHub выключены.

## Правила работы

Ветки, коммиты, pull request и code review описаны в [CONTRIBUTING.md](https://github.com/tusumba/.github/blob/main/CONTRIBUTING.md). Коротко:

- ветка называется `feature/<номер задачи Redmine>-<пара слов>`, например `feature/18901-login`;
- номер задачи указывается в каждом коммите и в названии PR;
- в `main` изменения попадают только через PR с одним одобрением и зелёным CI, прямой push и force push запрещены.
