"""What a worker does with a job."""

import logging

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from relay.deliveries import Job, begin, finish
from relay.sender import send
from relay.settings import Settings

log = logging.getLogger("relay.worker")


def deliver(engine: Engine, job: Job, settings: Settings) -> None:
    with Session(engine) as session, session.begin():
        sending = begin(session, job, settings)
    if sending is None:
        return
    # No transaction is open while sending: a slow receiver would hold a database connection.
    outcome = send(sending, settings.send_timeout)
    with Session(engine) as session, session.begin():
        finish(session, sending, outcome, settings)
    log.info(
        "delivery %s try %d: %s",
        job.delivery_id,
        sending.attempt,
        outcome.error or outcome.status_code,
    )
