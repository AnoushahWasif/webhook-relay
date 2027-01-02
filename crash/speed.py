"""The speed run: python -m crash.speed [--out FILE]. Needs Linux and Docker, takes three minutes.

Everything shares one machine: PostgreSQL, Redis, the relay, the callers and the receiver. So the
numbers are what this machine manages with all of that on it, not what the relay could do alone.
"""

import argparse
import contextlib
import json
import math
import os
import random
import socket
import statistics
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import httpx2
from cryptography.fernet import Fernet
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from crash.run import (
    API,
    DATABASE,
    NOTHING_ON_DISK,
    REDIS,
    Receiver,
    Stack,
    add_account,
    empty,
    running,
    start_stores,
)
from relay.deliveries import claim_due
from relay.settings import Settings

CALLERS = 16
PATIENCE = 60.0  # an event that hasn't arrived after this counts as not arrived
NO_LIMITS = {"RELAY_ENDPOINT_LIMIT": "1000000", "RELAY_ACCOUNT_LIMIT": "1000000"}

Results = dict[str, float]


@dataclass
class Sent:
    at: dict[int, float] = field(default_factory=dict)
    answered: dict[int, float] = field(default_factory=dict)


def percentile(values: Sequence[float], share: float) -> float:
    return sorted(values)[max(0, math.ceil(share * len(values)) - 1)]


def environment(key: str, **changes: str) -> dict[str, str]:
    """The defaults, apart from where things are. One caller stands for many, so no request limit"""
    return (
        os.environ
        | {
            "RELAY_DATABASE_URL": DATABASE,
            "RELAY_REDIS_URL": REDIS,
            "RELAY_SECRET_KEY": key,
            "RELAY_ALLOWED_NETWORKS": "127.0.0.1/32",
            "RELAY_REQUEST_RATE": "1000000",
            "WORKERS": "16",
        }
        | changes
    )


@contextlib.contextmanager
def relay(key: str, **changes: str) -> Iterator[None]:
    with running(Stack("relay", "none", environment(key, **changes), random.Random(0))):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            with contextlib.suppress(httpx2.HTTPError):
                if httpx2.get(f"{API}/health").status_code == 200:
                    time.sleep(3)  # the workers take longer than the API and can't be asked
                    yield
                    return
            time.sleep(0.1)
        raise SystemExit("the API didn't start")


def send(client: httpx2.Client, api_key: str, n: int, sent: Sent) -> None:
    headers = {"Authorization": f"Bearer {api_key}", "Idempotency-Key": str(n)}
    event = {"type": "order.paid", "data": {"n": n}}
    start = time.monotonic()
    client.post(f"{API}/v1/events", json=event, headers=headers).raise_for_status()
    sent.at[n], sent.answered[n] = start, time.monotonic()


def flat_out(keys: Sequence[str], seconds: float) -> Sent:
    sent, stop = Sent(), time.monotonic() + seconds

    def caller(first: int) -> None:
        with httpx2.Client(timeout=30) as client:
            n = first
            while time.monotonic() < stop:
                send(client, keys[n % len(keys)], n, sent)
                n += CALLERS

    with ThreadPoolExecutor(CALLERS) as pool:
        list(pool.map(caller, range(CALLERS)))
    return sent


def steady(keys: Sequence[str], per_second: float, seconds: float) -> Sent:
    sent, start = Sent(), time.monotonic()
    with httpx2.Client(timeout=30) as client, ThreadPoolExecutor(CALLERS) as pool:

        def one(n: int) -> None:
            time.sleep(max(0.0, start + n / per_second - time.monotonic()))
            send(client, keys[n % len(keys)], n, sent)

        list(pool.map(one, range(int(per_second * seconds))))
    return sent


def wait_for(receiver: Receiver, sent: Sent) -> None:
    deadline = max(sent.at.values()) + PATIENCE
    while time.monotonic() < deadline and any(n not in receiver.arrivals for n in sent.at):
        time.sleep(0.2)


def delays(receiver: Receiver, sent: Sent) -> list[float]:
    """Seconds from sending each event until the receiver had it."""
    return [
        receiver.arrivals[n][0][0] - at if receiver.arrivals.get(n) else math.inf
        for n, at in sent.at.items()
    ]


def shown(name: str, waits: list[float]) -> Results:
    arrived = sum(w <= PATIENCE for w in waits) / len(waits)
    found = {f"{name}_p50": percentile(waits, 0.5), f"{name}_p95": percentile(waits, 0.95)}
    # JSON has no infinity.
    return {k: min(v, PATIENCE) for k, v in found.items()} | {f"{name}_arrived": arrived}


def speed(engine: Engine, accounts: int, seconds: float, name: str) -> Results:
    key, receiver = Fernet.generate_key().decode(), Receiver()
    empty(engine)
    keys = [add_account(engine, [receiver.url], key) for _ in range(accounts)]
    with relay(key):
        sent = flat_out(keys, seconds)
        start, accepted_by = min(sent.at.values()), max(sent.answered.values())
        wait_for(receiver, sent)
    times = [sent.answered[n] - at for n, at in sent.at.items()]
    arrived = [first[0][0] for first in receiver.arrivals.values()]
    return {
        f"{name}_accepted_per_second": len(sent.at) / (accepted_by - start),
        f"{name}_answer_p50": percentile(times, 0.5),
        f"{name}_answer_p99": percentile(times, 0.99),
        f"{name}_sent_per_second": len(arrived) / (max(arrived) - start),
    }


def normal_day(engine: Engine) -> Results:
    key, receiver = Fernet.generate_key().decode(), Receiver()
    empty(engine)
    keys = [add_account(engine, [receiver.url], key) for _ in range(20)]
    with relay(key):
        sent = steady(keys, per_second=50, seconds=15)
        wait_for(receiver, sent)
    return shown("steady", delays(receiver, sent))


def bad_neighbour(engine: Engine, name: str, **changes: str) -> Results:
    """One account has 200 deliveries waiting for receivers that take the request and never answer.
    Another sends five events a second to a receiver that works."""
    key, receiver = Fernet.generate_key().decode(), Receiver()
    empty(engine)
    with socket.create_server(("127.0.0.1", 0), backlog=1_000) as silent:
        hangs = f"http://127.0.0.1:{silent.getsockname()[1]}/"
        noisy = add_account(engine, [hangs] * 10, key)
        shop = add_account(engine, [receiver.url], key)
        with relay(key, **changes):
            with httpx2.Client(timeout=30) as client:
                for n in range(20):
                    send(client, noisy, n, Sent())
            time.sleep(2)
            sent = steady([shop], per_second=5, seconds=15)
            wait_for(receiver, sent)
    return shown(name, delays(receiver, sent))


def looking_for_work(engine: Engine) -> Results:
    """How long the dispatcher's query takes: a few endpoints far behind, then very many."""
    settings = Settings(
        _env_file=None, database_url=DATABASE, secret_key=Fernet.generate_key().decode()
    )
    found = {}
    for name, accounts, endpoints, each in [("few", 50, 1, 4_000), ("many", 1_000, 10, 20)]:
        empty(engine)
        values = {"accounts": accounts, "endpoints": endpoints, "each": each}
        with engine.begin() as connection:
            for statement in BACKLOG:
                connection.execute(text(statement), values)
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text("VACUUM ANALYZE"))
        times = []
        for _ in range(20):
            with Session(engine) as session, session.begin():
                start = time.monotonic()
                jobs = claim_due(session, settings.batch, settings)
                times.append(time.monotonic() - start)
                if len(jobs) != settings.batch:
                    raise SystemExit(f"expected a full batch, got {len(jobs)}")
                session.rollback()
        found[f"look_{name}"] = statistics.median(times)
    return found


BACKLOG = [
    "INSERT INTO accounts (id, name, api_key_hash)"
    " SELECT gen_random_uuid(), 'x', decode(md5(i::text), 'hex')"
    " FROM generate_series(1, :accounts) i",
    "INSERT INTO endpoints (id, account_id, url, secret)"
    " SELECT gen_random_uuid(), id, 'http://127.0.0.1:9/', ''"
    " FROM accounts, generate_series(1, :endpoints)",
    "INSERT INTO events (id, account_id, idempotency_key, request_hash, type, body)"
    " SELECT gen_random_uuid(), id, i::text, '', 'a', '{}'"
    " FROM accounts, generate_series(1, :each) i",
    "INSERT INTO deliveries (id, event_id, endpoint_id, next_attempt_at)"
    " SELECT gen_random_uuid(), e.id, p.id, now() - random() * interval '1 day'"
    " FROM events e JOIN endpoints p ON p.account_id = e.account_id",
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    engine = start_stores(NOTHING_ON_DISK)
    parts: list[Callable[[], Results]] = [
        lambda: speed(engine, accounts=20, seconds=10, name="all"),
        lambda: speed(engine, accounts=1, seconds=4, name="one"),
        lambda: normal_day(engine),
        lambda: bad_neighbour(engine, "limits"),
        lambda: bad_neighbour(engine, "no_limits", **NO_LIMITS),
        lambda: looking_for_work(engine),
    ]
    results: Results = {"cores": float(os.cpu_count() or 0)}
    for part in parts:
        found = part()
        print(json.dumps(found), flush=True)
        results |= found
    if args.out:
        args.out.write_text(json.dumps(results), encoding="utf-8")
    if results["limits_arrived"] < 1 or results["limits_p95"] > 3:
        print("one account held up another", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
