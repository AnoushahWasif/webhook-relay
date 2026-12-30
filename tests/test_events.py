"""Accepting an event, against a real PostgreSQL."""

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from relay.events import KeyReused, accept
from tests.conftest import Caller

PAID = {"type": "order.paid", "data": {"order": 1001}}


def send(caller: Caller, event: Any = PAID, key: str | None = "k1") -> Response:
    headers = caller.headers | ({"Idempotency-Key": key} if key is not None else {})
    return caller.client.post("/v1/events", json=event, headers=headers)


def count(engine: Engine, table: str) -> int:
    with engine.connect() as connection:
        return int(connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())  # noqa: S608


def test_an_event_goes_to_every_active_endpoint(shop: Caller, engine: Engine) -> None:
    active = [shop.add_endpoint("https://a.example/hook"), shop.add_endpoint("https://b.example/")]
    paused = shop.add_endpoint("https://c.example/")
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE endpoints SET active = false WHERE id = :id"), {"id": paused}
        )
    response = send(shop)
    assert response.status_code == 202
    assert "Idempotent-Replayed" not in response.headers
    shown = shop.client.get(f"/v1/events/{response.json()['id']}", headers=shop.headers).json()
    assert shown["type"] == "order.paid"
    assert {d["endpoint_id"] for d in shown["deliveries"]} == set(active)
    assert {(d["status"], d["attempts"]) for d in shown["deliveries"]} == {("pending", 0)}


def test_an_event_nobody_listens_to_is_still_saved(shop: Caller, engine: Engine) -> None:
    assert send(shop).status_code == 202
    assert (count(engine, "events"), count(engine, "deliveries")) == (1, 0)


def test_the_text_to_send_is_kept_exactly(shop: Caller, engine: Engine) -> None:
    data = {"z": 1, "a": [1.5, None, True], "name": "عنوشہ", "odd": "\u0000 \ud800"}
    raw = json.dumps({"type": "order.paid", "data": data})
    response = shop.client.post(
        "/v1/events",
        content=raw,
        headers=shop.headers | {"Idempotency-Key": "k", "Content-Type": "application/json"},
    )
    assert response.status_code == 202
    with engine.connect() as connection:
        body = connection.execute(text("SELECT body FROM events")).scalar_one()
    sent = json.loads(body)
    assert list(sent) == ["type", "timestamp", "data"]
    assert list(sent["data"].items()) == list(data.items())  # order kept too


# The idempotency key


def test_the_same_event_again_is_saved_once(shop: Caller, engine: Engine) -> None:
    shop.add_endpoint()
    first, again = send(shop), send(shop)
    assert again.status_code == 202
    assert again.json() == first.json()
    assert again.headers["Idempotent-Replayed"] == "true"
    assert (count(engine, "events"), count(engine, "deliveries")) == (1, 1)


def test_key_order_does_not_make_it_a_different_event(shop: Caller) -> None:
    first = send(shop, {"type": "a", "data": {"x": 1, "y": 2}})
    assert send(shop, {"data": {"y": 2, "x": 1}, "type": "a"}).json() == first.json()


@pytest.mark.parametrize(
    "other", [{"type": "order.paid", "data": {"order": 1002}}, PAID | {"type": "order.sent"}]
)
def test_a_used_key_with_a_different_event_is_refused(
    shop: Caller, engine: Engine, other: Any
) -> None:
    send(shop)
    assert send(shop, other).status_code == 409
    assert count(engine, "events") == 1


def test_accounts_do_not_share_keys(shop: Caller, rival: Caller) -> None:
    ours, theirs = send(shop), send(rival, {"type": "x", "data": {}})
    assert (ours.status_code, theirs.status_code) == (202, 202)
    assert ours.json() != theirs.json()


def test_the_same_event_many_times_at_once_is_saved_once(shop: Caller, engine: Engine) -> None:
    shop.add_endpoint()
    with ThreadPoolExecutor(16) as pool:
        responses = list(pool.map(lambda _: send(shop), range(48)))
    assert {r.status_code for r in responses} == {202}
    assert len({r.json()["id"] for r in responses}) == 1
    assert sum("Idempotent-Replayed" not in r.headers for r in responses) == 1
    assert (count(engine, "events"), count(engine, "deliveries")) == (1, 1)


def test_a_key_is_free_again_when_the_first_try_was_rolled_back(
    shop: Caller, engine: Engine
) -> None:
    with Session(engine) as session:
        accept(session, shop.account_id, "k1", "order.paid", {"order": 1001})
        session.rollback()
    response = send(shop)
    assert response.status_code == 202
    assert "Idempotent-Replayed" not in response.headers


def test_a_second_try_waits_for_the_first(shop: Caller, engine: Engine) -> None:
    with ThreadPoolExecutor(1) as pool, Session(engine) as session:
        first = accept(session, shop.account_id, "k1", "order.paid", {"order": 1001})
        second = pool.submit(send, shop)
        with pytest.raises(TimeoutError):
            second.result(timeout=0.5)
        session.commit()
        response = second.result(timeout=10)
    assert response.json()["id"] == str(first.event_id)
    assert response.headers["Idempotent-Replayed"] == "true"


# All or nothing


def test_an_event_is_never_saved_without_its_deliveries(shop: Caller, engine: Engine) -> None:
    shop.add_endpoint()
    with engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE deliveries ADD CONSTRAINT broken CHECK (false) NOT VALID")
        )
    try:
        quiet = TestClient(shop.client.app, raise_server_exceptions=False)
        broken = Caller(quiet, shop.account_id, shop.headers)
        response = send(broken)
        assert response.status_code == 500
        assert "deliveries" not in response.text
        assert count(engine, "events") == 0
    finally:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE deliveries DROP CONSTRAINT broken"))
    assert send(shop).status_code == 202


def test_commits_wait_for_the_disk(engine: Engine) -> None:
    with engine.connect() as connection:
        assert connection.execute(text("SHOW synchronous_commit")).scalar_one() == "on"


def test_accept_leaves_a_different_event_alone(shop: Caller, engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        accept(session, shop.account_id, "k", "a", {})
    with Session(engine) as session, pytest.raises(KeyReused):
        accept(session, shop.account_id, "k", "b", {})


# Bad input


@pytest.mark.parametrize("key", [None, "", "has space", "tab\t", "x" * 256])
def test_a_bad_idempotency_key(shop: Caller, engine: Engine, key: str | None) -> None:
    assert send(shop, key=key).status_code == 422
    assert count(engine, "events") == 0


@pytest.mark.parametrize(
    "event",
    [
        {},
        {"type": "order.paid"},
        {"type": "", "data": {}},
        {"type": "order..paid", "data": {}},
        {"type": "order.paid\n", "data": {}},
        {"type": "a" * 129, "data": {}},
        {"type": "order.paid", "data": [1]},
        {"type": "order.paid", "data": {}, "extra": 1},
    ],
)
def test_a_bad_event(shop: Caller, engine: Engine, event: Any) -> None:
    assert send(shop, event).status_code == 422
    assert count(engine, "events") == 0


@pytest.mark.parametrize(
    "raw",
    [
        '{"type": "a", "data": {"secret": NaN}}',
        '{"type": "a", "data": {"secret": -Infinity}}',
        '{"type": "a", "data": {"secret": 1e999}}',
        '{"type": "a", "data": {"secret": ' + "[" * 20_000 + "]" * 20_000 + "}}",
        '{"type": "a", "data": {"secret": ' + "9" * 5_000 + "}}",
        '{"type": "a", "data": {"secret"',
        "",
    ],
    ids=["nan", "infinity", "overflow", "deep", "huge number", "cut off", "empty"],
)
def test_text_that_is_not_plain_json(shop: Caller, engine: Engine, raw: str) -> None:
    headers = shop.headers | {"Idempotency-Key": "k", "Content-Type": "application/json"}
    response = shop.client.post("/v1/events", content=raw, headers=headers)
    assert response.status_code in (400, 422)
    assert "secret" not in response.text
    assert count(engine, "events") == 0


# Who may see what


def test_another_account_cannot_see_an_event(shop: Caller, rival: Caller) -> None:
    path = f"/v1/events/{send(shop).json()['id']}"
    assert shop.client.get(path, headers=shop.headers).status_code == 200
    theirs = rival.client.get(path, headers=rival.headers)
    missing = rival.client.get(f"/v1/events/{uuid4()}", headers=rival.headers)
    assert (theirs.status_code, theirs.json()) == (404, missing.json())


def test_an_event_does_not_reach_another_accounts_endpoint(shop: Caller, rival: Caller) -> None:
    ours, theirs = shop.add_endpoint(), rival.add_endpoint()
    event = UUID(send(shop).json()["id"])
    shown = shop.client.get(f"/v1/events/{event}", headers=shop.headers).json()
    assert [d["endpoint_id"] for d in shown["deliveries"]] == [ours]
    assert theirs != ours
