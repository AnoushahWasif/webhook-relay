"""One HTTP request to a receiver, with a hard end."""

import asyncio
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpcore2

from relay.addresses import CheckedConnections, Network, NotPublic
from relay.deliveries import Outcome, Sending
from relay.signing import sign

MAX_RETRY_AFTER = 86_400.0
# The same words when the name doesn't exist. Otherwise this would tell anyone with an account
# which internal names do.
NO_PUBLIC_ADDRESS = "no public address"


def send(
    sending: Sending,
    secret: str,
    timeout: float,
    allowed: Sequence[Network] = (),
    connections: httpcore2.AsyncNetworkBackend | None = None,
) -> Outcome:
    started_at, start = datetime.now(UTC), time.monotonic()
    status_code, error, retry_after = None, None, 0.0
    connections = connections or CheckedConnections(allowed)
    try:
        status_code, header = asyncio.run(_post(sending, secret, timeout, connections))
        retry_after = parse_retry_after(header, datetime.now(UTC))
    # Fixed words, not the exception's text, which can name internal addresses.
    except (TimeoutError, httpcore2.TimeoutException):
        error = "timed out"
    except NotPublic:
        error = NO_PUBLIC_ADDRESS
    except httpcore2.ConnectError:
        error = "could not connect"
    except (httpcore2.NetworkError, httpcore2.ProtocolError):
        error = "the connection failed"
    duration_ms = round((time.monotonic() - start) * 1000)
    return Outcome(started_at, duration_ms, status_code, error, retry_after)


async def _post(
    sending: Sending, secret: str, timeout: float, connections: httpcore2.AsyncNetworkBackend
) -> tuple[int, str | None]:
    body, timestamp = sending.body.encode(), int(time.time())
    headers: dict[bytes | str, bytes | str] = {
        # httpcore2 leaves the brackets off an IPv6 address.
        "Host": urlsplit(sending.url).netloc,
        "Content-Type": "application/json",
        "User-Agent": "webhook-relay",
        # The same on every try, so the receiver can drop a repeat.
        "Webhook-Id": str(sending.event_id),
        "Webhook-Timestamp": str(timestamp),
        "Webhook-Signature": sign(secret, str(sending.event_id), timestamp, body),
    }
    # httpcore2 and not httpx2: it takes our own way to connect, never follows a redirect and
    # never reads proxy settings. Its timeouts start over with every byte, so a receiver that
    # drips its answer could hold a worker for hours. The one around it covers everything.
    async with (
        asyncio.timeout(timeout),
        httpcore2.AsyncConnectionPool(network_backend=connections) as pool,
        pool.stream(
            "POST",
            sending.url,
            headers=headers,
            content=body,
            extensions={"timeout": {"connect": timeout}},
        ) as response,
    ):
        answered = {name.lower(): value for name, value in response.headers}
        retry_after = answered.get(b"retry-after")
        return response.status, retry_after.decode("latin-1") if retry_after else None


def parse_retry_after(value: str | None, now: datetime) -> float:
    """Seconds, or a date. Anything else counts as not asked."""
    if value is None:
        return 0
    value = value.strip()
    if value.isascii() and value.isdigit():
        return min(float(value[:10]), MAX_RETRY_AFTER)
    try:
        when = parsedate_to_datetime(value)
    except ValueError:
        return 0
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return min(max((when - now).total_seconds(), 0), MAX_RETRY_AFTER)
