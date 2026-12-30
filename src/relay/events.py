"""Saving an event so that "accepted" means it can't be lost."""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import func, insert, literal, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from relay.tables import Delivery, Endpoint, Event


# How deep Python can go on its own depends on its version, and a receiver may manage less.
MAX_DEPTH = 64


class KeyReused(Exception):
    """The idempotency key already belongs to a different event."""


@dataclass(frozen=True)
class Accepted:
    event_id: UUID
    replayed: bool


def too_deep(value: object, limit: int = MAX_DEPTH) -> bool:
    level = [value]
    for _ in range(limit):
        level = [
            child
            for parent in level
            if isinstance(parent, dict | list)
            for child in (parent.values() if isinstance(parent, dict) else parent)
        ]
        if not level:
            return False
    return any(isinstance(value, dict | list) for value in level)


def to_json(value: object) -> str:
    """Raises ValueError for NaN and Infinity, which aren't JSON."""
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def accept(
    session: Session, account_id: UUID, idempotency_key: str, event_type: str, data: object
) -> Accepted:
    """Save the event and one delivery per active endpoint. The caller commits."""
    request_hash = hashlib.sha256(
        json.dumps([event_type, data], sort_keys=True, allow_nan=False).encode()
    ).digest()
    event_id = uuid4()
    sent = {"type": event_type, "timestamp": datetime.now(UTC).isoformat(), "data": data}
    # Two requests with the same key at once: the second waits here until the first commits, then
    # inserts nothing. If the first rolls back, the second one's insert goes through.
    saved = session.scalar(
        pg_insert(Event)
        .values(
            id=event_id,
            account_id=account_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            type=event_type,
            body=to_json(sent),
        )
        .on_conflict_do_nothing(index_elements=["account_id", "idempotency_key"])
        .returning(Event.id)
    )
    if saved is None:
        first = session.execute(
            select(Event.id, Event.request_hash).where(
                Event.account_id == account_id, Event.idempotency_key == idempotency_key
            )
        ).one()
        if first.request_hash != request_hash:
            raise KeyReused
        return Accepted(first.id, replayed=True)

    # PostgreSQL makes the ids: an insert from a select runs no Python per row.
    session.execute(
        insert(Delivery).from_select(
            ["id", "event_id", "endpoint_id"],
            select(func.gen_random_uuid(), literal(event_id), Endpoint.id).where(
                Endpoint.account_id == account_id, Endpoint.active
            ),
            include_defaults=False,
        )
    )
    return Accepted(event_id, replayed=False)
