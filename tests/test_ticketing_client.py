"""Клиент ticketing-service: GET /internal/events/stats с сервисным токеном (OpenAPI Ticketing)."""

import uuid
from collections.abc import Callable

import httpx
import pytest
from tusumba_common import InternalClient

from app.clients.ticketing import EventSales, TicketingClient, TicketingUnavailable
from app.schemas.events import Money
from tests.conftest import SERVICE_TOKEN

Handler = Callable[[httpx.Request], httpx.Response]


def ticketing_client(handler: Handler) -> TicketingClient:
    http = InternalClient(base_url="http://ticketing", transport=httpx.MockTransport(handler))
    return TicketingClient("http://ticketing", client=http)


def item(event_id: str, participants: int = 1) -> dict[str, object]:
    return {
        "event_id": event_id,
        "participants": participants,
        "tickets_sold": 2,
        "revenue": {"amount": 100000, "currency": "RUB"},
    }


def echo(request: httpx.Request) -> httpx.Response:
    ids = request.url.params.get_list("event_id")
    return httpx.Response(200, json={"items": [item(event_id) for event_id in ids]})


async def test_returns_stats_and_sends_service_token() -> None:
    requests: list[httpx.Request] = []
    paid, free = uuid.uuid4(), uuid.uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return echo(request)

    stats = await ticketing_client(handler).event_stats([paid, free])

    assert stats[paid] == EventSales(
        event_id=paid, participants=1, tickets_sold=2, revenue=Money(amount=100000)
    )
    assert set(stats) == {paid, free}
    assert requests[0].url.path == "/internal/events/stats"
    assert requests[0].url.params.get_list("event_id") == [str(paid), str(free)]
    assert requests[0].headers["X-Service-Token"] == SERVICE_TOKEN


async def test_many_events_are_requested_in_batches_of_100() -> None:
    sizes: list[int] = []
    event_ids = [uuid.uuid4() for _ in range(150)]

    def handler(request: httpx.Request) -> httpx.Response:
        sizes.append(len(request.url.params.get_list("event_id")))
        return echo(request)

    stats = await ticketing_client(handler).event_stats(event_ids)

    assert sizes == [100, 50]
    assert set(stats) == set(event_ids)


def refuse(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


@pytest.mark.parametrize(
    "handler",
    [
        refuse,
        lambda request: httpx.Response(403, json={"error": {"code": "forbidden"}}),
        lambda request: httpx.Response(503, json={"error": {"code": "sales_stats_unavailable"}}),
        lambda request: httpx.Response(200, json={"items": [{"event_id": "x"}]}),
    ],
    ids=["no-connection", "wrong-token", "unavailable", "unexpected-body"],
)
async def test_errors_mean_ticketing_unavailable(handler: Handler) -> None:
    with pytest.raises(TicketingUnavailable):
        await ticketing_client(handler).event_stats([uuid.uuid4()])
