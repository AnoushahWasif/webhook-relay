import math
import threading
import time
from collections.abc import Callable
from uuid import UUID

from starlette.types import ASGIApp, Message, Receive, Scope, Send

TOO_LARGE = b'{"detail":"The request body is too large"}'


class RequestLimit:
    """So many requests a second for each account, and a few more in a burst.

    Counted in this process only, so the real limit is this times the number of API processes.
    Counting in Redis would be exact, but then no Redis would mean no events accepted.
    """

    def __init__(
        self, rate: float, burst: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._rate, self._burst, self._clock = rate, burst, clock
        self._left: dict[UUID, tuple[float, float]] = {}  # requests left, and when that was
        self._lock = threading.Lock()

    def wait(self, account_id: UUID) -> int:
        """Count a request. 0 if it may go ahead, otherwise the seconds to wait."""
        with self._lock:
            now = self._clock()
            left, since = self._left.get(account_id, (self._burst, now))
            left = min(self._burst, left + (now - since) * self._rate)
            if left < 1:
                return math.ceil((1 - left) / self._rate)
            self._left[account_id] = left - 1, now
            return 0


class BodyLimit:
    """Refuses a body over the limit, counting what arrives: Content-Length can lie or be absent."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        body = bytearray()
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > self.max_bytes:
                headers = [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(TOO_LARGE)).encode()),
                    (b"connection", b"close"),
                ]
                await send({"type": "http.response.start", "status": 413, "headers": headers})
                await send({"type": "http.response.body", "body": TOO_LARGE})
                return

        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)
