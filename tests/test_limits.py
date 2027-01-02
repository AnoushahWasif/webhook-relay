from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from relay.api import create_app
from relay.limits import RequestLimit
from relay.settings import Settings
from tests.conftest import Caller, new_caller


def test_a_burst_then_a_steady_rate() -> None:
    now, shop = 100.0, uuid4()
    limit = RequestLimit(rate=2, burst=3, clock=lambda: now)
    assert [limit.wait(shop) for _ in range(4)] == [0, 0, 0, 1]
    now += 0.5
    assert [limit.wait(shop) for _ in range(2)] == [0, 1]
    now += 3_600  # a quiet hour doesn't save up more than one burst
    assert [limit.wait(shop) for _ in range(4)] == [0, 0, 0, 1]


def test_the_wait_is_long_enough() -> None:
    now, shop = 0.0, uuid4()
    limit = RequestLimit(rate=0.1, burst=1, clock=lambda: now)
    assert (limit.wait(shop), limit.wait(shop)) == (0, 10)
    now += 10
    assert limit.wait(shop) == 0


def test_asking_too_early_does_not_make_the_wait_longer() -> None:
    now, shop = 0.0, uuid4()
    limit = RequestLimit(rate=1, burst=1, clock=lambda: now)
    limit.wait(shop)
    for _ in range(9):
        now += 0.1
        assert limit.wait(shop) == 1
    now += 0.11
    assert limit.wait(shop) == 0


def test_many_threads_get_no_more_than_the_burst() -> None:
    shop, limit = uuid4(), RequestLimit(rate=1, burst=50, clock=lambda: 0.0)
    with ThreadPoolExecutor(16) as pool:
        waits = list(pool.map(lambda _: limit.wait(shop), range(500)))
    assert waits.count(0) == 50


@pytest.fixture
def small(engine: Engine, database_url: str) -> Iterator[TestClient]:
    settings = Settings(
        _env_file=None,
        database_url=database_url,
        request_rate=0.01,
        request_burst=12,
        max_endpoints=3,
    )
    with TestClient(create_app(settings)) as client:
        yield client


def test_one_account_over_its_rate_does_not_stop_another(small: TestClient, engine: Engine) -> None:
    shop, rival = new_caller(small, engine, "shop"), new_caller(small, engine, "rival")
    event = {"type": "a", "data": {}}
    codes = []
    for i in range(14):
        headers = rival.headers | {"Idempotency-Key": str(i)}
        answer = small.post("/v1/events", json=event, headers=headers)
        codes.append(answer.status_code)
    assert codes == [202] * 12 + [429] * 2
    assert int(answer.headers["Retry-After"]) == 100
    assert small.get("/v1/endpoints", headers=rival.headers).status_code == 429
    assert small.get("/v1/endpoints", headers=shop.headers).status_code == 200


def add(caller: Caller) -> int:
    json = {"url": "https://example.com/"}
    return caller.client.post("/v1/endpoints", json=json, headers=caller.headers).status_code


def test_only_so_many_endpoints_can_be_on(small: TestClient, engine: Engine) -> None:
    shop, rival = new_caller(small, engine, "shop"), new_caller(small, engine, "rival")

    def switch(endpoint: str, active: bool) -> int:
        path = f"/v1/endpoints/{endpoint}"
        return small.patch(path, json={"active": active}, headers=shop.headers).status_code

    first = shop.add_endpoint()
    assert [add(shop) for _ in range(3)] == [201, 201, 409]
    assert add(rival) == 201
    assert switch(first, True) == 200  # it's on already, so nothing is added
    assert switch(first, False) == 200
    assert add(shop) == 201
    assert switch(first, True) == 409


def test_adding_many_at_once_does_not_get_around_it(small: TestClient, engine: Engine) -> None:
    shop = new_caller(small, engine, "shop")
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: add(shop), range(8)))
    assert sorted(codes) == [201] * 3 + [409] * 5
