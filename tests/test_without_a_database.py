"""Settings, the size limit, and what callers see when PostgreSQL is down."""

import asyncio
import socket
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.types import Message, Receive, Scope, Send

from relay.api import create_app
from relay.events import MAX_DEPTH, too_deep
from relay.limits import BodyLimit
from relay.settings import Settings


def settings(url: str, **extra: int) -> Settings:
    return Settings(_env_file=None, database_url=url, **extra)  # type: ignore[arg-type]


@pytest.fixture
def down() -> Iterator[TestClient]:
    with socket.socket() as taken:  # bound but not listening, so nothing answers on this port
        taken.bind(("127.0.0.1", 0))
        port = taken.getsockname()[1]
        app = create_app(
            settings(f"postgresql://relay:hunter2@127.0.0.1:{port}/x", max_event_bytes=1_024)
        )
        with TestClient(app) as client:
            yield client


HEADERS = {"Authorization": "Bearer relay_x", "Idempotency-Key": "k"}


def test_no_database_means_503_and_never_accepted(down: TestClient) -> None:
    response = down.post("/v1/events", json={"type": "a", "data": {}}, headers=HEADERS)
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert "hunter2" not in response.text
    assert down.get("/health").status_code == 503


def test_a_body_over_the_limit_is_refused_before_anything_else(down: TestClient) -> None:
    big = {"type": "a", "data": {"x": "y" * 2_000}}
    assert down.post("/v1/events", json=big, headers=HEADERS).status_code == 413


def test_the_limit_counts_what_arrives_not_what_was_announced() -> None:
    async def reads_all(scope: Scope, receive: Receive, send: Send) -> None:
        message = await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": message["body"]})

    async def run(chunks: list[bytes]) -> tuple[int, bytes]:
        messages: list[Message] = [
            {"type": "http.request", "body": c, "more_body": i < len(chunks) - 1}
            for i, c in enumerate(chunks)
        ]
        sent: list[Message] = []

        async def receive() -> Message:
            return messages.pop(0)

        async def send(message: Message) -> None:
            sent.append(message)

        scope: Scope = {"type": "http", "headers": [(b"content-length", b"1")]}
        await BodyLimit(reads_all, max_bytes=10)(scope, receive, send)
        return sent[0]["status"], sent[1]["body"]

    assert asyncio.run(run([b"12345", b"67890"])) == (200, b"1234567890")
    assert asyncio.run(run([b"12345", b"67890", b"1"]))[0] == 413


def test_a_caller_who_hangs_up_halfway_reaches_nothing() -> None:
    async def never(scope: Scope, receive: Receive, send: Send) -> None:
        raise AssertionError("half a request must not be handled")

    messages: list[Message] = [
        {"type": "http.request", "body": b"half", "more_body": True},
        {"type": "http.disconnect"},
    ]

    async def receive() -> Message:
        return messages.pop(0)

    async def send(message: Message) -> None:
        raise AssertionError("nobody is listening")

    asyncio.run(BodyLimit(never, max_bytes=10)({"type": "http"}, receive, send))


def nested(depth: int) -> object:
    value: object = 1
    for i in range(depth):
        value = [value] if i % 2 else {"a": value}
    return value


def test_how_deep_an_event_may_be() -> None:
    assert not too_deep(1)
    assert not too_deep({})
    assert not too_deep(nested(MAX_DEPTH))
    assert too_deep(nested(MAX_DEPTH + 1))
    assert too_deep({"shallow": 1, "deep": nested(5_000)})


@pytest.mark.parametrize("url", ["", "mysql://x/y", "relay.db", "sqlite:///x"])
def test_only_postgresql(url: str) -> None:
    with pytest.raises(ValidationError):
        settings(url)


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+psycopg"])
def test_the_password_does_not_show_when_settings_are_printed(scheme: str) -> None:
    made = settings(f"{scheme}://relay:hunter2@db/x")
    assert made.database_url.get_secret_value() == "postgresql+psycopg://relay:hunter2@db/x"
    assert "hunter2" not in repr(made)
