"""The usual simple design, to compare with: save the event, hand it to Celery, answer.

Written for this comparison and kept fair: it saves before it queues, retries failed sends as
often, and its Redis has the default settings, which save to disk now and then. SIMPLE_LATE_ACKS=1
adds what is usually suggested next: a job is only removed from Redis once it's done.
"""

import os
from typing import Any
from uuid import uuid4

import httpx2
from celery import Celery
from fastapi import FastAPI
from sqlalchemy import create_engine, text

engine = create_engine(os.environ["SIMPLE_DATABASE_URL"], pool_pre_ping=True)
celery = Celery("simple", broker=os.environ["SIMPLE_REDIS_URL"])
celery.conf.update(
    task_ignore_result=True,
    broker_connection_retry_on_startup=True,
    # Jobs a dead worker had fetched go to another one after an hour, looked for every 100 seconds.
    # That is late and not lost, so it's made short here, like the relay's own waiting times.
    broker_transport_options={
        "visibility_timeout": 3,
        "unacked_restore_throttle": 1,  # look every 10 seconds
        "unacked_mutex_expire": 5,
    },
)
if os.environ.get("SIMPLE_LATE_ACKS") == "1":
    celery.conf.update(task_acks_late=True, task_reject_on_worker_lost=True)
api = FastAPI()


@celery.task(  # type: ignore[untyped-decorator]
    name="simple.deliver",
    autoretry_for=(Exception,),
    max_retries=19,
    default_retry_delay=0.5,
)
def deliver(event_id: str, n: int) -> None:
    response = httpx2.post(
        os.environ["SIMPLE_RECEIVER"],
        json={"data": {"n": n}},
        headers={"Webhook-Id": event_id},
        timeout=2,
    )
    response.raise_for_status()
    mark_delivered(event_id)


def mark_delivered(event_id: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE simple_events SET status = 'delivered' WHERE id = :id"), {"id": event_id}
        )


def save(event_id: str, n: int) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO simple_events VALUES (:id, :n, 'pending')"), {"id": event_id, "n": n}
        )


def enqueue(event_id: str, n: int) -> None:
    deliver.delay(event_id, n)


@api.post("/v1/events", status_code=202)
def send_event(event: dict[str, Any]) -> dict[str, str]:
    event_id, n = str(uuid4()), event["data"]["n"]
    save(event_id, n)
    enqueue(event_id, n)
    return {"id": event_id}
