"""One HTTP request to a receiver, with a hard end."""

import asyncio
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx2

from relay.deliveries import Outcome, Sending

MAX_RETRY_AFTER = 86_400.0


def send(sending: Sending, timeout: float) -> Outcome:
    started_at, start = datetime.now(UTC), time.monotonic()
    status_code, error, retry_after = None, None, 0.0
    try:
        status_code, header = asyncio.run(_post(sending, timeout))
        retry_after = parse_retry_after(header, datetime.now(UTC))
    # Fixed words, not the exception's text, which can name internal addresses.
    except (TimeoutError, httpx2.TimeoutException):
        error = "timed out"
    except httpx2.ConnectError:
        error = "could not connect"
    except (httpx2.HTTPError, httpx2.InvalidURL):
        error = "the connection failed"
    duration_ms = round((time.monotonic() - start) * 1000)
    return Outcome(started_at, duration_ms, status_code, error, retry_after)


async def _post(sending: Sending, timeout: float) -> tuple[int, str | None]:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "webhook-relay",
        # The same on every try, so the receiver can drop a repeat.
        "Webhook-Id": str(sending.event_id),
        "Webhook-Timestamp": str(int(time.time())),
    }
    # httpx's own timeout starts over with every byte, so a receiver that drips its answer could
    # hold a worker for hours. This one covers everything.
    async with (
        asyncio.timeout(timeout),
        httpx2.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client,
        client.stream("POST", sending.url, content=sending.body, headers=headers) as response,
    ):
        return response.status_code, response.headers.get("Retry-After")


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
