"""Queueing, sending, retrying and parking, against a real PostgreSQL and a local receiver."""

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from standardwebhooks import Webhook, WebhookVerificationError

from relay import dispatcher, worker_tasks
from relay.deliveries import (
    ENDPOINT_OFF,
    NOT_REPORTED,
    Job,
    Outcome,
    begin,
    claim_due,
    finish,
    wait,
)
from relay.dispatcher import run_once
from relay.queue import QueueDown
from relay.settings import Settings
from relay.worker_tasks import deliver
from tests.conftest import Caller
from tests.receiver import Receiver, receiving


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    with receiving() as receiver:
        yield receiver


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(
        _env_file=None,
        database_url=database_url,
        allowed_networks="127.0.0.1/32",
        retry_delays=(10, 100),
        send_timeout=2,
        send_lease=60,
        queue_lease=60,
    )


@dataclass
class FakeQueue:
    jobs: list[Job] = field(default_factory=list)
    size: int = 1_000
    down_after: int | None = None

    def room(self) -> int:
        return self.size

    def publish(self, job: Job) -> None:
        if self.down_after is not None and len(self.jobs) >= self.down_after:
            raise QueueDown
        self.jobs.append(job)


def send_event(caller: Caller, key: str = "k") -> str:
    response = caller.client.post(
        "/v1/events",
        json={"type": "order.paid", "data": {"n": 1}},
        headers=caller.headers | {"Idempotency-Key": key},
    )
    assert response.status_code == 202, response.text
    return str(response.json()["id"])


def shown(caller: Caller, event_id: str) -> dict[str, Any]:
    event = caller.client.get(f"/v1/events/{event_id}", headers=caller.headers).json()
    [delivery] = event["deliveries"]
    full = caller.client.get(f"/v1/deliveries/{delivery['id']}", headers=caller.headers)
    return dict(full.json())


def later(engine: Engine, seconds: float) -> None:
    """Move every waiting delivery closer, as if this much time had passed."""
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE deliveries SET next_attempt_at = next_attempt_at - :s * interval '1 s'"),
            {"s": seconds},
        )


def due_in(engine: Engine) -> float:
    with engine.connect() as connection:
        query = "SELECT extract(epoch FROM next_attempt_at - now()) FROM deliveries"
        return float(connection.execute(text(query)).scalar_one())


def work(engine: Engine, settings: Settings) -> int:
    """Queue what is due and send it, as a dispatcher and a worker would."""
    queue = FakeQueue()
    run_once(engine, queue, settings)
    for job in queue.jobs:
        deliver(engine, job, settings)
    return len(queue.jobs)


# Sending and retrying


def test_an_event_arrives(
    shop: Caller, engine: Engine, settings: Settings, receiver: Receiver
) -> None:
    shop.add_endpoint(receiver.url)
    event = send_event(shop)
    assert work(engine, settings) == 1
    delivery = shown(shop, event)
    assert (delivery["status"], delivery["attempts"]) == ("delivered", 1)
    assert [(a["status_code"], a["error"]) for a in delivery["history"]] == [(204, None)]
    assert receiver.requests[0][0]["webhook-id"] == event
    later(engine, 10_000)
    assert work(engine, settings) == 0


def test_a_failure_is_tried_again_later_with_the_same_id_and_body(
    shop: Caller, engine: Engine, settings: Settings, receiver: Receiver
) -> None:
    receiver.answers = [500, 204]
    shop.add_endpoint(receiver.url)
    event = send_event(shop)
    work(engine, settings)
    waiting = shown(shop, event)
    assert (waiting["status"], waiting["last_error"]) == ("pending", "HTTP 500")
    assert 7 < due_in(engine) <= 12  # 10 seconds, a fifth more or less
    assert work(engine, settings) == 0
    later(engine, 12)
    assert work(engine, settings) == 1
    done = shown(shop, event)
    assert (done["status"], done["attempts"], done["last_error"]) == ("delivered", 2, None)
    first, second = receiver.requests
    assert (first[0]["webhook-id"], first[1]) == (second[0]["webhook-id"], second[1])


def test_after_the_last_try_it_is_parked_and_can_be_sent_again(
    shop: Caller, engine: Engine, settings: Settings, receiver: Receiver
) -> None:
    receiver.answers = [500, 500, 500, 204]
    shop.add_endpoint(receiver.url)
    event = send_event(shop)
    for _ in range(5):
        work(engine, settings)
        later(engine, 1_000)
    parked = shown(shop, event)
    assert (parked["status"], parked["attempts"]) == ("failed", 3)
    assert len(receiver.requests) == 3
    failed = shop.client.get("/v1/deliveries?status=failed", headers=shop.headers).json()
    assert [d["id"] for d in failed] == [parked["id"]]

    path = f"/v1/deliveries/{parked['id']}/resend"
    assert shop.client.post(path, headers=shop.headers).status_code == 202
    assert shop.client.post(path, headers=shop.headers).status_code == 409  # already waiting
    work(engine, settings)
    done = shown(shop, event)
    assert (done["status"], len(done["history"])) == ("delivered", 4)


def test_a_receiver_can_ask_for_a_longer_wait_but_not_a_shorter_one(
    shop: Caller, engine: Engine, settings: Settings, receiver: Receiver
) -> None:
    receiver.answers = [(503, {"Retry-After": "500"}), (503, {"Retry-After": "1"})]
    shop.add_endpoint(receiver.url)
    send_event(shop)
    work(engine, settings)
    assert 490 < due_in(engine) <= 500
    later(engine, 500)
    work(engine, settings)
    assert 79 < due_in(engine) <= 120


def test_waits_differ(settings: Settings) -> None:
    waits = [wait(1, 0, settings) for _ in range(50)]
    assert all(8 <= w <= 12 for w in waits)
    assert len(set(waits)) > 1


def test_gone_turns_the_endpoint_off(
    shop: Caller, engine: Engine, settings: Settings, receiver: Receiver
) -> None:
    receiver.answers = [410]
    endpoint = shop.add_endpoint(receiver.url)
    first = send_event(shop, "1")
    queue = FakeQueue()
    run_once(engine, queue, settings)
    second = send_event(shop, "2")
    deliver(engine, queue.jobs[0], settings)
    assert (shown(shop, first)["status"], shown(shop, first)["last_error"]) == (
        "failed",
        "HTTP 410",
    )
    work(engine, settings)
    waiting = shown(shop, second)
    assert (waiting["status"], waiting["last_error"], waiting["attempts"]) == (
        "failed",
        ENDPOINT_OFF,
        0,
    )
    assert len(receiver.requests) == 1

    resend = f"/v1/deliveries/{waiting['id']}/resend"
    assert shop.client.post(resend, headers=shop.headers).status_code == 409
    changed = shop.client.patch(
        f"/v1/endpoints/{endpoint}", json={"active": True}, headers=shop.headers
    )
    assert changed.json()["active"] is True
    assert shop.client.post(resend, headers=shop.headers).status_code == 202


# Crashes. A crash is a step that never happens, so each test leaves one out.


def test_a_job_lost_in_redis_is_queued_again(
    shop: Caller, engine: Engine, settings: Settings, receiver: Receiver
) -> None:
    shop.add_endpoint(receiver.url)
    event = send_event(shop)
    lost = FakeQueue()
    assert run_once(engine, lost, settings) == 1
    assert work(engine, settings) == 0
    later(engine, 60)
    assert work(engine, settings) == 1
    assert shown(shop, event)["status"] == "delivered"
    deliver(engine, lost.jobs[0], settings)  # the lost job turns up after all
    assert len(receiver.requests) == 1


def test_the_same_job_twice_is_sent_once(
    shop: Caller, engine: Engine, settings: Settings, receiver: Receiver
) -> None:
    receiver.answers = [500]
    shop.add_endpoint(receiver.url)
    send_event(shop)
    queue = FakeQueue()
    run_once(engine, queue, settings)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: deliver(engine, queue.jobs[0], settings), range(8)))
    assert len(receiver.requests) == 1


def test_a_worker_that_dies_while_sending(
    shop: Caller, engine: Engine, settings: Settings, receiver: Receiver
) -> None:
    shop.add_endpoint(receiver.url)
    event = send_event(shop)
    queue = FakeQueue()
    run_once(engine, queue, settings)
    with Session(engine) as session, session.begin():
        assert begin(session, queue.jobs[0], settings)
    assert work(engine, settings) == 0
    later(engine, 60)
    assert work(engine, settings) == 1
    assert (shown(shop, event)["status"], shown(shop, event)["attempts"]) == ("delivered", 2)


def test_a_worker_that_dies_on_the_last_try(
    shop: Caller, engine: Engine, settings: Settings, receiver: Receiver
) -> None:
    shop.add_endpoint(receiver.url)
    event = send_event(shop)
    for _ in range(settings.max_attempts):
        queue = FakeQueue()
        run_once(engine, queue, settings)
        with Session(engine) as session, session.begin():
            assert begin(session, queue.jobs[0], settings)
        later(engine, 60)
    assert work(engine, settings) == 0
    parked = shown(shop, event)
    assert (parked["status"], parked["last_error"]) == ("failed", NOT_REPORTED)


def answered(status: int) -> Outcome:
    return Outcome(datetime.now(UTC), 5, status_code=status)


@pytest.mark.parametrize(("late", "status"), [(204, "delivered"), (500, "pending")])
def test_a_worker_that_was_given_up_on_reports_after_all(
    shop: Caller, engine: Engine, settings: Settings, late: int, status: str
) -> None:
    shop.add_endpoint()
    event = send_event(shop)
    queue = FakeQueue()
    run_once(engine, queue, settings)
    with Session(engine) as session, session.begin():
        slow = begin(session, queue.jobs[0], settings)
    assert slow
    later(engine, 60)
    run_once(engine, queue, settings)
    with Session(engine) as session, session.begin():
        second = begin(session, queue.jobs[1], settings)
    assert second
    with Session(engine) as session, session.begin():
        finish(session, slow, answered(late), settings)
    delivery = shown(shop, event)
    assert (delivery["status"], len(delivery["history"])) == (status, 1)
    # Its failure doesn't disturb the try that's running now.
    with Session(engine) as session, session.begin():
        finish(session, second, answered(204), settings)
    assert shown(shop, event)["status"] == "delivered"


def test_a_late_failure_does_not_undo_a_delivery(
    shop: Caller, engine: Engine, settings: Settings
) -> None:
    shop.add_endpoint()
    event = send_event(shop)
    queue = FakeQueue()
    run_once(engine, queue, settings)
    with Session(engine) as session, session.begin():
        sending = begin(session, queue.jobs[0], settings)
    assert sending
    for status in (204, 500, 410):
        with Session(engine) as session, session.begin():
            finish(session, sending, answered(status), settings)
    assert shown(shop, event)["status"] == "delivered"
    endpoints = shop.client.get("/v1/endpoints", headers=shop.headers).json()
    assert endpoints[0]["active"] is True


# The dispatcher


def test_two_dispatchers_share_the_work(shop: Caller, engine: Engine, settings: Settings) -> None:
    shop.add_endpoint()
    for i in range(20):
        send_event(shop, str(i))
    with Session(engine) as one, Session(engine) as two, one.begin(), two.begin():
        first, second = claim_due(one, 12, settings), claim_due(two, 12, settings)
    assert (len(first), len(second)) == (12, 8)
    assert len({job.delivery_id for job in first + second}) == 20


def test_a_full_queue_gets_nothing_more(shop: Caller, engine: Engine, settings: Settings) -> None:
    shop.add_endpoint()
    for i in range(3):
        send_event(shop, str(i))
    assert run_once(engine, FakeQueue(size=0), settings) == 0
    assert run_once(engine, FakeQueue(size=2), settings) == 2
    assert run_once(engine, FakeQueue(), settings) == 1


def test_redis_going_down_halfway(shop: Caller, engine: Engine, settings: Settings) -> None:
    shop.add_endpoint()
    for i in range(5):
        send_event(shop, str(i))
    queue = FakeQueue(down_after=2)
    with pytest.raises(QueueDown):
        run_once(engine, queue, settings)
    again = FakeQueue()
    later(engine, dispatcher.TRY_AGAIN)
    assert run_once(engine, again, settings) == 3
    assert len({job.delivery_id for job in queue.jobs + again.jobs}) == 5


@pytest.mark.parametrize("trouble", ["redis", "database"])
def test_the_dispatcher_outlives_an_outage(
    shop: Caller,
    engine: Engine,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    trouble: str,
) -> None:
    from sqlalchemy.exc import OperationalError

    monkeypatch.setattr(dispatcher, "TRY_AGAIN", 0.01)
    shop.add_endpoint()
    send_event(shop)
    stop = threading.Event()
    real: Callable[..., int] = run_once
    calls = 0

    def flaky(*args: Any) -> int:
        nonlocal calls
        calls += 1
        if calls <= 2:
            raise QueueDown if trouble == "redis" else OperationalError("x", {}, Exception("down"))
        queued = real(*args)
        if queued:
            stop.set()
        return queued

    monkeypatch.setattr(dispatcher, "run_once", flaky)
    queue = FakeQueue()
    runner = threading.Thread(target=dispatcher.run, args=(engine, queue, settings, stop))
    runner.start()
    runner.join(timeout=10)
    assert not runner.is_alive()
    assert len(queue.jobs) == 1


# Who may see and change what


def test_another_account_cannot_touch_a_delivery_or_endpoint(
    shop: Caller, rival: Caller, engine: Engine
) -> None:
    endpoint = shop.add_endpoint()
    delivery = shown(shop, send_event(shop))["id"]
    with engine.begin() as connection:
        connection.execute(text("UPDATE deliveries SET status = 'failed'"))
    ask = rival.client.request
    for method, path in [
        ("GET", f"/v1/deliveries/{delivery}"),
        ("POST", f"/v1/deliveries/{delivery}/resend"),
        ("PATCH", f"/v1/endpoints/{endpoint}"),
        ("POST", f"/v1/endpoints/{endpoint}/secret"),
    ]:
        response = ask(method, path, headers=rival.headers, json={"active": False})
        assert response.status_code == 404, path
    assert ask("GET", "/v1/deliveries", headers=rival.headers).json() == []
    assert shop.client.get("/v1/endpoints", headers=shop.headers).json()[0]["active"] is True


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "status=lost"])
def test_a_bad_filter(shop: Caller, query: str) -> None:
    assert shop.client.get(f"/v1/deliveries?{query}", headers=shop.headers).status_code == 422


# Signatures


def test_the_receiver_can_check_every_try_with_the_official_library(
    shop: Caller, engine: Engine, settings: Settings, receiver: Receiver
) -> None:
    _, secret = shop.add_signed_endpoint(receiver.url)
    receiver.answers = [500, 204]
    event = send_event(shop)
    work(engine, settings)
    later(engine, 20)
    work(engine, settings)
    assert len(receiver.requests) == 2
    for headers, body in receiver.requests:
        assert Webhook(secret).verify(body, headers)["type"] == "order.paid"
        assert headers["webhook-id"] == event
        with pytest.raises(WebhookVerificationError):
            Webhook(secret).verify(body.replace(b"1", b"2"), headers)
        with pytest.raises(WebhookVerificationError):
            Webhook(secret).verify(body, headers | {"webhook-id": "another"})


def test_a_new_secret_is_used_for_the_tries_still_to_come(
    shop: Caller, engine: Engine, settings: Settings, receiver: Receiver
) -> None:
    endpoint, old = shop.add_signed_endpoint(receiver.url)
    receiver.answers = [401, 204]
    send_event(shop)
    work(engine, settings)
    path = f"/v1/endpoints/{endpoint}/secret"
    new = shop.client.post(path, headers=shop.headers).json()["secret"]
    later(engine, 20)
    work(engine, settings)
    [(before, body), (after, _)] = receiver.requests
    assert Webhook(old).verify(body, before)
    assert Webhook(new).verify(body, after)
    with pytest.raises(WebhookVerificationError):
        Webhook(old).verify(body, after)


def test_nothing_is_sent_unsigned_when_the_key_is_wrong(
    shop: Caller, engine: Engine, settings: Settings, receiver: Receiver
) -> None:
    shop.add_endpoint(receiver.url)
    event = send_event(shop)
    wrong = settings.model_copy(update={"secret_key": SecretStr(Fernet.generate_key().decode())})
    work(engine, wrong)
    assert receiver.requests == []
    waiting = shown(shop, event)
    assert (waiting["status"], waiting["last_error"]) == (
        "pending",
        "the signing secret can't be read",
    )
    later(engine, 20)
    work(engine, settings)
    assert shown(shop, event)["status"] == "delivered"


def test_an_internal_name_is_refused_when_sending(
    shop: Caller, engine: Engine, settings: Settings, receiver: Receiver
) -> None:
    shop.add_endpoint(receiver.url.replace("127.0.0.1", "localhost"))
    event = send_event(shop)
    work(engine, settings.model_copy(update={"allowed_networks": ()}))
    assert receiver.requests == []
    assert shown(shop, event)["last_error"] == "no public address"


# PostgreSQL going away


def gone() -> OperationalError:
    return OperationalError("UPDATE deliveries", {"secret": "hunter2"}, Exception("hunter2"))


def test_a_short_outage_after_the_send_causes_no_repeat(
    shop: Caller,
    engine: Engine,
    settings: Settings,
    receiver: Receiver,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shop.add_endpoint(receiver.url)
    event, tries = send_event(shop), 0

    def comes_back(*args: Any) -> None:
        nonlocal tries
        tries += 1
        if tries < 3:
            raise gone()
        finish(*args)

    monkeypatch.setattr(worker_tasks, "finish", comes_back)
    monkeypatch.setattr(worker_tasks, "SAVE_AGAIN", 0.01)
    work(engine, settings)
    assert (shown(shop, event)["status"], tries) == ("delivered", 3)
    assert len(receiver.requests) == 1


@pytest.mark.parametrize("answer", [204, 500])
def test_a_save_that_worked_but_was_not_confirmed_counts_once(
    shop: Caller,
    engine: Engine,
    settings: Settings,
    receiver: Receiver,
    monkeypatch: pytest.MonkeyPatch,
    answer: int,
) -> None:
    receiver.answers = [answer]
    shop.add_endpoint(receiver.url)
    event, tries = send_event(shop), 0

    def loses_the_answer(session: Session, *args: Any) -> None:
        nonlocal tries
        tries += 1
        finish(session, *args)
        if tries == 1:
            session.commit()
            raise gone()

    monkeypatch.setattr(worker_tasks, "finish", loses_the_answer)
    monkeypatch.setattr(worker_tasks, "SAVE_AGAIN", 0.01)
    work(engine, settings)
    delivery = shown(shop, event)
    assert tries == 2
    assert delivery["status"] == ("delivered" if answer == 204 else "pending")
    assert [a["status_code"] for a in delivery["history"]] == [answer]


def test_a_long_outage_gives_up_before_the_lease_is_over(
    shop: Caller,
    engine: Engine,
    settings: Settings,
    receiver: Receiver,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    shop.add_endpoint(receiver.url)
    event = send_event(shop)
    short = settings.model_copy(update={"send_timeout": 0.5, "send_lease": 1})

    def stays_away(*args: Any) -> None:
        raise gone()

    with monkeypatch.context() as outage:
        outage.setattr(worker_tasks, "finish", stays_away)
        outage.setattr(worker_tasks, "SAVE_AGAIN", 0.1)
        start = time.monotonic()
        work(engine, short)
    assert time.monotonic() - start < 1
    assert "not saved: OperationalError" in caplog.text
    assert "hunter2" not in caplog.text
    later(engine, 2)
    work(engine, settings)
    assert shown(shop, event)["status"] == "delivered"
    assert len(receiver.requests) == 2


def test_an_outage_before_the_send_sends_nothing(
    shop: Caller,
    engine: Engine,
    settings: Settings,
    receiver: Receiver,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    shop.add_endpoint(receiver.url)
    event = send_event(shop)

    def away(*args: Any) -> None:
        raise gone()

    with monkeypatch.context() as outage:
        outage.setattr(worker_tasks, "begin", away)
        work(engine, settings)
    assert receiver.requests == []
    assert "not started: OperationalError" in caplog.text
    assert "hunter2" not in caplog.text
    later(engine, 60)
    work(engine, settings)
    assert (shown(shop, event)["status"], shown(shop, event)["attempts"]) == ("delivered", 1)
