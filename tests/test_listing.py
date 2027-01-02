from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, event, text

from tests.conftest import Caller

FILL = (
    "WITH v AS (INSERT INTO events"
    " (id, account_id, idempotency_key, request_hash, type, body, created_at)"
    " SELECT gen_random_uuid(), :account, i::text, '', 'n.' || i, '{}',"
    # Ten events at each moment, so the order has ties to settle.
    " now() - (i / 10) * interval '1 second' FROM generate_series(1, :events) i"
    " RETURNING id, type)"
    " INSERT INTO deliveries (id, event_id, endpoint_id, status)"
    " SELECT gen_random_uuid(), v.id, p.id,"
    " CASE WHEN v.type IN ('n.7', 'n.11') THEN 'failed' ELSE 'delivered' END"
    " FROM v, endpoints p WHERE p.account_id = :account"
)


def fill(engine: Engine, caller: Caller, events: int) -> None:
    with engine.begin() as connection:
        connection.execute(text(FILL), {"account": caller.account_id, "events": events})


def page(caller: Caller, query: str) -> Any:
    answer = caller.client.get(f"/v1/deliveries?{query}", headers=caller.headers)
    assert answer.status_code == 200, answer.text
    return answer.json()


@pytest.mark.parametrize("limit", [1, 7, 100])
def test_pages_show_everything_once(shop: Caller, engine: Engine, limit: int) -> None:
    for name in "ab":
        shop.add_endpoint(f"https://{name}.example/")
    fill(engine, shop, 24)
    found: list[dict[str, Any]] = []
    while rows := page(shop, f"limit={limit}" + (f"&before={found[-1]['id']}" if found else "")):
        found += rows
    assert len(found) == len({d["id"] for d in found}) == 48
    times = [d["created_at"] for d in found]
    assert times == sorted(times, reverse=True)


def test_new_events_do_not_shift_the_next_page(shop: Caller, engine: Engine) -> None:
    shop.add_endpoint()
    fill(engine, shop, 10)
    first = page(shop, "limit=5")
    shop.client.post(
        "/v1/events",
        json={"type": "late", "data": {}},
        headers=shop.headers | {"Idempotency-Key": "late"},
    )
    second = page(shop, f"limit=5&before={first[-1]['id']}")
    assert len({d["id"] for d in first + second}) == 10


def test_a_delivery_says_what_and_where(shop: Caller, engine: Engine) -> None:
    shop.add_endpoint("https://a.example/hook")
    fill(engine, shop, 12)
    failed = page(shop, "status=failed")
    assert [(d["event_type"], d["url"]) for d in failed] == [
        ("n.7", "https://a.example/hook"),
        ("n.11", "https://a.example/hook"),
    ]


def test_a_page_cannot_start_at_someone_elses_delivery(
    shop: Caller, rival: Caller, engine: Engine
) -> None:
    shop.add_endpoint()
    fill(engine, shop, 1)
    for before in (page(shop, "")[0]["id"], str(uuid4())):
        answer = rival.client.get(f"/v1/deliveries?before={before}", headers=rival.headers)
        assert (answer.status_code, answer.json()) == (404, {"detail": "No such delivery"})


@pytest.mark.parametrize("query", ["", "status=failed"])
def test_a_long_history_is_not_read_for_one_page(shop: Caller, engine: Engine, query: str) -> None:
    shop.add_endpoint()
    fill(engine, shop, 50_000)
    with engine.begin() as connection:
        connection.execute(text("ANALYZE"))
    statements: list[tuple[str, Any]] = []

    def note(_c: Any, _cursor: Any, statement: str, values: Any, *_: Any) -> None:
        statements.append((statement, values))

    app_engine = shop.client.app.state.engine  # type: ignore[attr-defined]
    event.listen(app_engine, "before_cursor_execute", note)
    assert page(shop, query)
    statement, values = statements[-1]
    with engine.connect() as connection:
        plan = connection.exec_driver_sql(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", values)
        top = plan.scalar_one()[0]["Plan"]

    def steps(node: dict[str, Any]) -> list[tuple[int, str]]:
        rows = (node["Actual Rows"] + node.get("Rows Removed by Filter", 0)) * node["Actual Loops"]
        below = [step for child in node.get("Plans", []) for step in steps(child)]
        return [(int(rows), node["Node Type"]), *below]

    assert max(steps(top))[0] < 1_000, steps(top)
