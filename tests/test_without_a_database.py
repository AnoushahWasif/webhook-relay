"""Settings, the size limit, and what callers see when PostgreSQL is down."""

import asyncio
import socket
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.types import Message, Receive, Scope, Send

from relay.api import create_app
from relay.events import MAX_DEPTH, too_deep
from relay.limits import BodyLimit
from relay.settings import Settings


def settings(url: str, **extra: Any) -> Settings:
    return Settings(_env_file=None, database_url=url, **extra)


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


@pytest.mark.parametrize("key", ["", "hunter2", "a" * 44, "é" * 44])
def test_a_key_that_cannot_encrypt_is_refused_and_not_repeated(key: str) -> None:
    with pytest.raises(ValidationError) as refused:
        settings("postgresql://db/x", secret_key=key)
    assert not key or key not in str(refused.value)


def test_a_key_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RELAY_SECRET_KEY")
    with pytest.raises(ValidationError, match="secret_key"):
        settings("postgresql://db/x")


def test_allowed_networks_as_written_in_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    assert settings("postgresql://db/x").allowed_networks == ()
    monkeypatch.setenv("RELAY_ALLOWED_NETWORKS", "10.1.0.0/16, fd00::/8,")
    allowed = settings("postgresql://db/x").allowed_networks
    assert [str(network) for network in allowed] == ["10.1.0.0/16", "fd00::/8"]
    monkeypatch.setenv("RELAY_ALLOWED_NETWORKS", "10.1.2.3/16")
    with pytest.raises(ValidationError):
        settings("postgresql://db/x")
