"""One request to a real local receiver. Needs no database."""

import contextlib
import json
import socket
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from ipaddress import ip_network
from uuid import uuid4

import pytest

from relay import sender
from relay.deliveries import Job, Outcome, Sending
from relay.sender import MAX_RETRY_AFTER, parse_retry_after
from relay.signing import new_secret
from tests.receiver import Receiver, receiving

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)


def sending(url: str, body: str = '{"type":"a","data":{"b":1}}') -> Sending:
    return Sending(Job(uuid4(), uuid4()), 1, uuid4(), url, b"", body)


def send(job: Sending, timeout: float) -> Outcome:
    return sender.send(job, new_secret(), timeout, [ip_network("127.0.0.1/32")])


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    with receiving() as receiver:
        yield receiver


def test_what_is_sent(receiver: Receiver) -> None:
    job = sending(receiver.url, '{"type":"a","data":{"z":1,"a":"\\u0639"}}')
    outcome = send(job, timeout=5)
    assert (outcome.ok, outcome.status_code, outcome.error) == (True, 204, None)
    [(headers, body)] = receiver.requests
    assert body == job.body.encode()
    assert headers["content-type"] == "application/json"
    assert headers["host"] in receiver.url
    assert headers["webhook-id"] == str(job.event_id)
    assert abs(int(headers["webhook-timestamp"]) - time.time()) < 5


@pytest.mark.parametrize(("status", "ok"), [(200, True), (299, True), (400, False), (503, False)])
def test_only_2xx_counts_as_received(receiver: Receiver, status: int, ok: bool) -> None:
    receiver.answers = [status]
    assert send(sending(receiver.url), timeout=5).ok is ok


def test_a_redirect_is_not_followed(receiver: Receiver) -> None:
    with receiving() as other:
        receiver.answers = [(307, {"Location": other.url})]
        outcome = send(sending(receiver.url), timeout=5)
    assert (outcome.ok, outcome.status_code) == (False, 307)
    assert other.requests == []


def drip(connection: socket.socket) -> None:
    with contextlib.suppress(OSError):
        connection.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
        for _ in range(100):
            connection.sendall(b"a")
            time.sleep(0.05)


def silence(connection: socket.socket) -> None:
    with contextlib.suppress(OSError):
        connection.recv(1)


@pytest.mark.parametrize("answer", [drip, silence])
def test_a_slow_receiver_is_cut_off_on_time(receiver: Receiver, answer: object) -> None:
    receiver.answers = [answer]  # type: ignore[list-item]
    start = time.monotonic()
    outcome = send(sending(receiver.url), timeout=0.5)
    assert outcome.error == "timed out"
    assert time.monotonic() - start < 2


def test_an_endless_answer_is_not_read(receiver: Receiver) -> None:
    def endless(connection: socket.socket) -> None:
        with contextlib.suppress(OSError):
            connection.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
            for _ in range(2_000):
                connection.sendall(b"x" * 65_536)

    receiver.answers = [endless]
    start = time.monotonic()
    assert send(sending(receiver.url), timeout=5).ok
    assert time.monotonic() - start < 2


def test_a_receiver_that_is_not_there() -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        outcome = send(sending(f"http://127.0.0.1:{taken.getsockname()[1]}/"), timeout=5)
    assert (outcome.ok, outcome.status_code) == (False, None)
    assert outcome.error in ("could not connect", "timed out")


def test_a_receiver_that_talks_nonsense(receiver: Receiver) -> None:
    receiver.answers = [lambda connection: connection.sendall(b"hello\r\n\r\n")]
    assert send(sending(receiver.url), timeout=5).error == "the connection failed"


def test_the_wait_a_receiver_asks_for(receiver: Receiver) -> None:
    receiver.answers = [(503, {"Retry-After": "120"})]
    assert send(sending(receiver.url), timeout=5).retry_after == 120


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        (None, 0),
        ("0", 0),
        (" 30 ", 30),
        ("-5", 0),
        ("1.5", 0),
        ("soon", 0),
        ("٣", 0),
        ("", 0),
        ("9" * 5_000, MAX_RETRY_AFTER),
        ("Wed, 30 Dec 2026 12:01:00 GMT", 60),
        ("Wed, 30 Dec 2026 12:01:00 -0000", 60),
        ("Wed, 30 Dec 2026 11:00:00 GMT", 0),
        ("Fri, 30 Dec 2039 12:00:00 GMT", MAX_RETRY_AFTER),
    ],
)
def test_reading_retry_after(value: str | None, seconds: float) -> None:
    assert parse_retry_after(value, NOW) == seconds


def test_the_body_is_valid_json(receiver: Receiver) -> None:
    send(sending(receiver.url), timeout=5)
    assert json.loads(receiver.requests[0][1])["data"] == {"b": 1}
