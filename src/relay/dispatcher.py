"""Finds due deliveries and queues them. Run one or several: python -m relay.dispatcher"""

import logging
import signal
import threading
from typing import Protocol

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from relay.db import make_engine
from relay.deliveries import Job, claim_due, park_unreported, release
from relay.queue import Queue, QueueDown
from relay.settings import Settings

log = logging.getLogger("relay.dispatcher")
TRY_AGAIN = 2.0


class Publisher(Protocol):
    def room(self) -> int: ...
    def publish(self, job: Job) -> None: ...


def run_once(engine: Engine, queue: Publisher, settings: Settings) -> int:
    """Queue one batch and return its size. Raises QueueDown after giving back what's left."""
    room = queue.room()
    with Session(engine) as session, session.begin():
        park_unreported(session, settings)
        jobs = claim_due(session, min(settings.batch, room), settings) if room else []
    # Committed first: a job must never reach a worker before its claim is saved.
    for i, job in enumerate(jobs):
        try:
            queue.publish(job)
        except QueueDown:
            with Session(engine) as session, session.begin():
                release(session, jobs[i:], TRY_AGAIN)
            raise
    return len(jobs)


def run(engine: Engine, queue: Publisher, settings: Settings, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            pause = 0.0 if run_once(engine, queue, settings) else settings.poll_seconds
        except QueueDown:
            log.error("Redis unreachable")
            pause = TRY_AGAIN
        except SQLAlchemyError as error:
            log.error("database trouble: %s", type(error).__name__)
            pause = TRY_AGAIN
        stop.wait(pause)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    settings = Settings()
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())
    engine, queue = make_engine(settings.database_url.get_secret_value()), Queue(settings)
    log.info("started")
    try:
        run(engine, queue, settings, stop)
    finally:
        queue.close()
        engine.dispose()
    log.info("stopped")


if __name__ == "__main__":
    main()
