"""What a worker does with a job."""

import logging
import time
from datetime import UTC, datetime

from cryptography.fernet import InvalidToken
from sqlalchemy import Engine
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.orm import Session

from relay.deliveries import Job, Outcome, Sending, begin, finish
from relay.sender import send
from relay.settings import Settings
from relay.signing import unlock

log = logging.getLogger("relay.worker")

UNREACHABLE = (OperationalError, InterfaceError)
SAVE_AGAIN = 0.5


def deliver(engine: Engine, job: Job, settings: Settings) -> None:
    # A little less than the lease, which is also when Celery ends this process.
    deadline = time.monotonic() + 0.9 * settings.send_lease
    try:
        with Session(engine) as session, session.begin():
            sending = begin(session, job, settings)
    except UNREACHABLE as error:
        # Nothing was sent. It's due again when its time is up.
        log.error("delivery %s not started: %s", job.delivery_id, type(error).__name__)
        return
    if sending is None:
        return
    # No transaction is open while sending: a slow receiver would hold a database connection.
    outcome = _try(sending, settings)
    if not _save(engine, sending, outcome, settings, deadline):
        return
    log.info(
        "delivery %s try %d: %s",
        job.delivery_id,
        sending.attempt,
        outcome.error or outcome.status_code,
    )


def _save(
    engine: Engine, sending: Sending, outcome: Outcome, settings: Settings, deadline: float
) -> bool:
    """Keep at it while PostgreSQL is away. Giving up means the event is sent again."""
    while True:
        try:
            with Session(engine) as session, session.begin():
                finish(session, sending, outcome, settings)
            return True
        except UNREACHABLE as error:
            if time.monotonic() + SAVE_AGAIN > deadline:
                # Not the error's text: it can hold the statement and its values.
                log.error(
                    "delivery %s try %d not saved: %s",
                    sending.job.delivery_id,
                    sending.attempt,
                    type(error).__name__,
                )
                return False
            time.sleep(SAVE_AGAIN)


def _try(sending: Sending, settings: Settings) -> Outcome:
    try:
        secret = unlock(sending.secret, settings.secret_key)
    except InvalidToken:
        # Counts as a failed try, so there are days to put the right key back. Never sent unsigned.
        log.error("delivery %s: RELAY_SECRET_KEY can't decrypt its secret", sending.job.delivery_id)
        return Outcome(datetime.now(UTC), 0, error="the signing secret can't be read", asked=False)
    return send(sending, secret, settings.send_timeout, settings.allowed_networks)
