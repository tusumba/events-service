from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from faststream.rabbit import Channel, RabbitBroker
from tusumba_common import install_error_handlers

from app.api import health, internal, v1
from app.clients.ticketing import TicketingClient
from app.consumers import register_consumers
from app.db import create_engine, create_sessionmaker
from app.events import publish_pending
from app.logging import configure_logging
from app.middleware import RequestIdMiddleware
from app.photos import DiskPhotoStorage
from app.settings import Settings


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    configure_logging(settings.service_name, settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings)
        app.state.sessionmaker = create_sessionmaker(engine)
        broker = RabbitBroker(
            settings.rabbitmq_url.get_secret_value(),
            default_channel=Channel(on_return_raises=True),
        )
        app.state.broker = broker
        app.state.ticketing_client = TicketingClient(settings.ticketing_url)
        register_consumers(broker, app.state.sessionmaker)
        scheduler = AsyncIOScheduler()
        try:
            await broker.start()
            scheduler.add_job(
                publish_pending,
                "interval",
                seconds=settings.outbox_poll_seconds,
                args=[app.state.sessionmaker, broker],
                max_instances=1,
                coalesce=True,
            )
            scheduler.start()
            yield
        finally:
            if scheduler.running:
                scheduler.shutdown(wait=True)
            await broker.stop()
            await app.state.ticketing_client.aclose()
            await engine.dispose()

    app = FastAPI(title=settings.service_name, lifespan=lifespan)
    app.state.settings = settings
    app.state.photo_storage = DiskPhotoStorage(settings.photos_dir)
    install_error_handlers(app)
    app.add_middleware(RequestIdMiddleware)
    app.include_router(health.router)
    app.include_router(v1.router)
    app.include_router(internal.router)
    return app
