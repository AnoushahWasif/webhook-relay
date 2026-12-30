"""What a worker does with a job."""

import logging
from datetime import UTC, datetime

from cryptography.fernet import InvalidToken
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from relay.deliveries import Job, Outcome, Sending, begin, finish
from relay.sender import send
from relay.settings import Settings
from relay.signing import unlock

log = logging.getLogger("relay.worker")


def deliver(engine: Engine, job: Job, settings: Settings) -> None:
    with Session(engine) as session, session.begin():
        sending = begin(session, job, settings)
    if sending is None:
        return
    # No transaction is open while sending: a slow receiver would hold a database connection.
    outcome = _try(sending, settings)
    with Session(engine) as session, session.begin():
        finish(session, sending, outcome, settings)
    log.info(
        "delivery %s try %d: %s",
        job.delivery_id,
        sending.attempt,
        outcome.error or outcome.status_code,
    )


def _try(sending: Sending, settings: Settings) -> Outcome:
    try:
        secret = unlock(sending.secret, settings.secret_key)
    except InvalidToken:
        # Counts as a failed try, so there are days to put the right key back. Never sent unsigned.
        log.error("delivery %s: RELAY_SECRET_KEY can't decrypt its secret", sending.job.delivery_id)
        return Outcome(datetime.now(UTC), 0, error="the signing secret can't be read")
    return send(sending, secret, settings.send_timeout, settings.allowed_networks)
