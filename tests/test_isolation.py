"""Goes through every route the API has, so a new one can't be left out."""

from typing import Any
from uuid import uuid4

import httpx2
from sqlalchemy import Engine, select, text

from relay.tables import Base
from tests.conftest import Caller

Route = tuple[str, str]
BODIES: dict[Route, Any] = {("PATCH", "/v1/endpoints/{endpoint_id}"): {"active": False}}
# These only ever add something to the caller's own account.
ADDING = {("POST", "/v1/endpoints"), ("POST", "/v1/events")}


def routes(caller: Caller) -> list[Route]:
    paths = caller.client.get("/openapi.json").json()["paths"]
    return [(m.upper(), path) for path in paths for m in paths[path] if path.startswith("/v1/")]


def ask(caller: Caller, route: Route, ids: dict[str, str]) -> httpx2.Response:
    method, path = route
    return caller.client.request(
        method, path.format(**ids), headers=caller.headers, json=BODIES.get(route)
    )


def prepare(shop: Caller, engine: Engine) -> dict[str, str]:
    """One of everything. The delivery has failed, so it could be sent again."""
    endpoint = shop.add_endpoint()
    event = shop.client.post(
        "/v1/events",
        json={"type": "a", "data": {}},
        headers=shop.headers | {"Idempotency-Key": "k"},
    ).json()["id"]
    with engine.begin() as connection:
        delivery = connection.scalar(text("UPDATE deliveries SET status = 'failed' RETURNING id"))
    return {"endpoint_id": endpoint, "event_id": event, "delivery_id": str(delivery)}


def everything(engine: Engine) -> list[Any]:
    with engine.connect() as connection:
        return [
            list(connection.execute(select(table).order_by(table.c.id)))
            for table in Base.metadata.sorted_tables
        ]


def test_no_route_gives_another_account_anything(
    shop: Caller, rival: Caller, engine: Engine
) -> None:
    ids = prepare(shop, engine)
    nobodys = dict.fromkeys(ids, str(uuid4()))
    before = everything(engine)
    for route in routes(rival):
        if route in ADDING:
            continue
        answer = ask(rival, route, ids)
        if "{" in route[1]:
            # The same as for an id that doesn't exist, so it can't be used to look for ids.
            missing = ask(rival, route, nobodys)
            assert (answer.status_code, answer.text) == (404, missing.text), route
        else:
            assert (answer.status_code, answer.json()) == (200, []), route
    assert everything(engine) == before


def test_the_owner_gets_through_with_the_same_requests(shop: Caller, engine: Engine) -> None:
    ids = prepare(shop, engine)
    # Turning the endpoint off comes last: a delivery can't be sent again to one that's off.
    for route in sorted(set(routes(shop)) - ADDING, key=lambda route: route in BODIES):
        answer = ask(shop, route, ids)
        assert answer.status_code in (200, 202), route
        assert answer.json(), route
