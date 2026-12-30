"""A receiver that checks signatures and drops repeats.

FAIL_FIRST makes it answer 500 to the first tries of each event.

GET / shows how often each event arrived and how often it was handled.
"""

import base64
import hashlib
import hmac
import json
import os
import sys
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock

FAIL_FIRST = int(os.environ.get("FAIL_FIRST", "0"))
SECRET = os.environ.get("WEBHOOK_SECRET", "")
MAX_AGE = 300  # seconds: an old request that someone recorded can't be sent again later
arrived: Counter[str] = Counter()
handled: Counter[str] = Counter()
lock = Lock()


def genuine(event_id: str, timestamp: str, signatures: str, body: bytes) -> bool:
    if not timestamp.isdecimal() or abs(time.time() - int(timestamp)) > MAX_AGE:
        return False
    key = base64.b64decode(SECRET.removeprefix("whsec_"))
    signed = f"{event_id}.{timestamp}.".encode() + body
    expected = "v1," + base64.b64encode(hmac.digest(key, signed, hashlib.sha256)).decode()
    return any(
        hmac.compare_digest(expected.encode(), given.encode()) for given in signatures.split(" ")
    )


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        event_id = self.headers.get("Webhook-Id", "")
        timestamp = self.headers.get("Webhook-Timestamp", "")
        if not genuine(event_id, timestamp, self.headers.get("Webhook-Signature", ""), body):
            self._answer(401)
            return
        with lock:
            arrived[event_id] += 1
            ready = arrived[event_id] > FAIL_FIRST
            # A real receiver keeps the ids it has handled in its database, in the same
            # transaction as the work. Memory is enough to show the idea.
            new = ready and not handled[event_id]
            if new:
                handled[event_id] += 1
        if new:
            print(f"handled {event_id}: {json.loads(body)['type']}", flush=True)
        self._answer(204 if ready else 500)

    def do_GET(self) -> None:
        with lock:
            counts = {"arrived": dict(arrived), "handled": dict(handled)}
        self._answer(200, json.dumps(counts).encode())

    def _answer(self, status: int, body: bytes = b"") -> None:
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


if __name__ == "__main__":
    if not SECRET:
        sys.exit("set WEBHOOK_SECRET to the secret you got when adding the endpoint")
    ThreadingHTTPServer(("0.0.0.0", 9000), Receiver).serve_forever()  # noqa: S104
