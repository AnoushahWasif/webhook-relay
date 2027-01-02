"""The life of a delivery, from due to delivered or failed. Every step is one transaction.

A delivery that is queued or being sent stays "pending" with a time in ``next_attempt_at``. If
whoever has it dies, that time passes and it's due again. Nothing has to notice the crash.

Times come from PostgreSQL, so machines with different clocks agree on what is due.
"""

import random
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, func, select, text, update
from sqlalchemy.orm import Session

from relay.settings import Settings
from relay.tables import DELIVERED, FAILED, PENDING, Attempt, Delivery, Endpoint, Event

GONE = 410
NOT_REPORTED = "the worker stopped before reporting the last try"
ENDPOINT_OFF = "the endpoint is off"


@dataclass(frozen=True)
class Job:
    delivery_id: UUID
    claim: UUID


@dataclass(frozen=True)
class Sending:
    job: Job
    attempt: int
    event_id: UUID
    url: str
    secret: bytes  # still encrypted
    body: str


@dataclass(frozen=True)
class Outcome:
    started_at: datetime
    duration_ms: int
    status_code: int | None = None
    error: str | None = None
    # Seconds the receiver asked us to wait.
    retry_after: float = 0
    # False when the receiver was never asked, so it says nothing about the endpoint.
    asked: bool = True

    @property
    def ok(self) -> bool:
        return self.status_code is not None and 200 <= self.status_code < 300


def _in(seconds: float) -> ColumnElement[datetime]:
    return func.now() + timedelta(seconds=seconds)


# Takes turns. Every endpoint's first delivery goes before anyone's second, and what is handed out
# already counts as turns taken. "waiting" jumps through the index from endpoint to endpoint, so
# neither a long backlog nor endpoints with nothing to send make it slow.
CLAIM = text("""
WITH RECURSIVE waiting AS (
    (SELECT endpoint_id FROM deliveries WHERE status = 'pending' ORDER BY endpoint_id LIMIT 1)
    UNION ALL
    SELECT (
        SELECT d.endpoint_id FROM deliveries d
        WHERE d.status = 'pending' AND d.endpoint_id > waiting.endpoint_id
        ORDER BY d.endpoint_id LIMIT 1
    )
    FROM waiting WHERE waiting.endpoint_id IS NOT NULL
), held AS (
    SELECT e.account_id, d.endpoint_id, count(*) AS taken
    FROM deliveries d JOIN endpoints e ON e.id = d.endpoint_id
    WHERE d.status = 'pending' AND d.claim IS NOT NULL AND d.next_attempt_at > now()
    GROUP BY e.account_id, d.endpoint_id
), by_endpoint AS (
    SELECT due.id, due.next_attempt_at, e.account_id, coalesce(held.taken, 0)
        + row_number() OVER (PARTITION BY e.id ORDER BY due.next_attempt_at, due.id) AS turn
    FROM waiting
    JOIN endpoints e ON e.id = waiting.endpoint_id
    LEFT JOIN held ON held.endpoint_id = e.id
    CROSS JOIN LATERAL (
        SELECT d.id, d.next_attempt_at FROM deliveries d
        WHERE d.endpoint_id = e.id AND d.status = 'pending' AND d.next_attempt_at <= now()
        ORDER BY d.next_attempt_at LIMIT :per_endpoint
    ) due
), by_account AS (
    SELECT b.id, b.next_attempt_at,
        coalesce((SELECT sum(taken) FROM held WHERE held.account_id = b.account_id), 0)
        + row_number() OVER (PARTITION BY b.account_id ORDER BY b.turn, b.next_attempt_at, b.id)
        AS turn
    FROM by_endpoint b WHERE b.turn <= :per_endpoint
), chosen AS (
    SELECT d.id FROM deliveries d JOIN (
        SELECT id FROM by_account WHERE turn <= :per_account
        ORDER BY turn, next_attempt_at, id LIMIT :most
    ) next ON next.id = d.id
    WHERE d.status = 'pending' AND d.next_attempt_at <= now()
    FOR UPDATE OF d SKIP LOCKED
)
UPDATE deliveries SET claim = gen_random_uuid(),
    next_attempt_at = now() + :lease * interval '1 second'
FROM chosen WHERE deliveries.id = chosen.id
RETURNING deliveries.id, deliveries.claim
""")


def claim_due(session: Session, limit: int, settings: Settings) -> list[Job]:
    """Take up to ``limit`` due deliveries. Two dispatchers never get the same one."""
    rows = session.execute(
        CLAIM,
        {
            "per_endpoint": settings.endpoint_limit,
            "per_account": settings.account_limit,
            "most": limit,
            "lease": settings.queue_lease,
        },
    )
    return [Job(id, claim) for id, claim in rows]


def release(session: Session, jobs: Collection[Job], seconds: float) -> None:
    """Give back deliveries that couldn't be queued."""
    session.execute(
        update(Delivery)
        .where(Delivery.claim.in_([job.claim for job in jobs]), Delivery.status == PENDING)
        .values(claim=None, next_attempt_at=_in(seconds))
        .execution_options(synchronize_session=False)
    )


def begin(session: Session, job: Job, settings: Settings) -> Sending | None:
    """Start a try. None if the job is out of date, so a job queued twice is sent once."""
    row = session.execute(
        select(Delivery, Event.body, Endpoint)
        .join(Event, Event.id == Delivery.event_id)
        .join(Endpoint, Endpoint.id == Delivery.endpoint_id)
        .where(
            Delivery.id == job.delivery_id,
            Delivery.claim == job.claim,
            Delivery.status == PENDING,
        )
        .with_for_update(of=Delivery)
    ).one_or_none()
    if row is None:
        return None
    delivery, body, endpoint = row
    if not endpoint.active:
        delivery.status, delivery.claim, delivery.last_error = FAILED, None, ENDPOINT_OFF
        return None
    if delivery.attempts >= settings.max_attempts:
        # A worker that died on the last try left no result, and there's no try left to find out.
        delivery.status, delivery.claim, delivery.last_error = FAILED, None, NOT_REPORTED
        return None
    claim = uuid4()
    delivery.claim = claim
    delivery.attempts += 1
    delivery.next_attempt_at = _in(settings.send_lease)
    return Sending(
        Job(job.delivery_id, claim),
        delivery.attempts,
        delivery.event_id,
        endpoint.url,
        endpoint.secret,
        body,
    )


def finish(session: Session, sending: Sending, outcome: Outcome, settings: Settings) -> None:
    # Each try has its own claim. If it's here already, an earlier save did go through and only the
    # answer to it was lost.
    if session.get(Attempt, sending.job.claim):
        return
    session.add(
        Attempt(
            id=sending.job.claim,
            delivery_id=sending.job.delivery_id,
            started_at=outcome.started_at,
            duration_ms=outcome.duration_ms,
            status_code=outcome.status_code,
            error=outcome.error,
        )
    )
    delivery = session.get_one(Delivery, sending.job.delivery_id, with_for_update=True)
    if outcome.ok:
        # Even when the delivery has moved on without this worker: the receiver has the event.
        delivery.status, delivery.claim, delivery.last_error = DELIVERED, None, None
        session.execute(
            update(Endpoint)
            .where(Endpoint.id == delivery.endpoint_id, Endpoint.failing_since.is_not(None))
            .values(failing_since=None)
        )
        return
    if delivery.claim != sending.job.claim or delivery.status != PENDING:
        return
    delivery.claim = None
    delivery.last_error = outcome.error or f"HTTP {outcome.status_code}"
    if outcome.asked:
        session.execute(
            update(Endpoint)
            .where(Endpoint.id == delivery.endpoint_id, Endpoint.failing_since.is_(None))
            .values(failing_since=func.now())
        )
    if outcome.status_code == GONE:
        session.get_one(Endpoint, delivery.endpoint_id).active = False
        delivery.status = FAILED
    elif sending.attempt >= settings.max_attempts:
        delivery.status = FAILED
        # Only here, when an event has had all its tries. Otherwise one failure after a quiet month
        # would be enough.
        session.execute(
            update(Endpoint)
            .where(
                Endpoint.id == delivery.endpoint_id,
                Endpoint.failing_since <= _in(-settings.turn_off_after),
            )
            .values(active=False)
        )
    else:
        delivery.next_attempt_at = _in(wait(sending.attempt, outcome.retry_after, settings))


def wait(attempt: int, retry_after: float, settings: Settings) -> float:
    # Up to a fifth more or less, so receivers that failed together aren't all retried together.
    delay = settings.retry_delays[attempt - 1] * random.uniform(0.8, 1.2)  # noqa: S311
    return max(delay, retry_after)


def resend(session: Session, delivery_id: UUID) -> bool:
    """Send a failed delivery again, with a full set of tries."""
    changed = session.scalar(
        update(Delivery)
        .where(Delivery.id == delivery_id, Delivery.status == FAILED)
        .values(status=PENDING, attempts=0, claim=None, last_error=None, next_attempt_at=func.now())
        .returning(Delivery.id)
    )
    return changed is not None
