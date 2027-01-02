"""The crash test: python -m crash.run DESIGN [--only TEXT] [--seeds N] [--out FILE]

One run: start everything, keep sending events, kill one part several times, start it again each
time, wait until nothing is left to do, then compare what the API accepted with what the receiver
got. Needs Linux and Docker.
"""

import argparse
import contextlib
import json
import os
import random
import signal
import subprocess
import sys
import threading
import time
from collections import defaultdict
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx2
from cryptography.fernet import Fernet
from pydantic import SecretStr
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from crash.launch import STEPS
from relay.accounts import create_account
from relay.signing import lock, new_secret
from relay.tables import Endpoint

DATABASE = "postgresql://relay:local-only@127.0.0.1:5442/crash_test"
REDIS = "redis://127.0.0.1:6389/0"
API = "http://127.0.0.1:8100"
NOTHING_ON_DISK = "--save '' --appendonly no"
KILLS = 5
AT_LEAST = 200  # events in a run, however fast the kills are over
PATIENCE = 90.0  # seconds for the kills, and again for what is left
QUIET = 8.0  # the simple design can't tell what is left, so: nothing new for this long

# Killed from outside at a random moment, since they are other people's programs.
FROM_OUTSIDE = {
    "redis": "Redis killed at a random moment",
    "postgres": "PostgreSQL killed at a random moment",
    "everything": "all of it at once",
}
TABLE = "CREATE TABLE IF NOT EXISTS simple_events (id uuid PRIMARY KEY, n int, status text)"
PARTS = {"relay": ["api", "dispatcher", "worker"], "simple": ["api", "worker"]}


class NotMeasured(Exception):
    pass


@dataclass
class Result:
    design: str
    step: str
    meaning: str
    seed: int
    kills: int
    accepted: int
    lost: int
    waiting: int  # not lost, but not arrived in time either
    repeated: int  # events that arrived more than once
    handled_twice: int  # the same after the receiver drops ids it has seen
    slowest: float  # seconds from accepted to arrived


class Receiver:
    def __init__(self) -> None:
        self.arrivals: dict[int, list[tuple[float, str]]] = defaultdict(list)
        self.last = time.monotonic()
        lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with lock:
                    outer.last = time.monotonic()
                    outer.arrivals[body["data"]["n"]].append(
                        (outer.last, self.headers["Webhook-Id"])
                    )
                with contextlib.suppress(OSError):  # the worker was killed meanwhile
                    self.send_response(204)
                    self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class Stack:
    """Runs the parts, and starts a part again whenever it's gone."""

    def __init__(self, design: str, step: str, env: dict[str, str], dice: random.Random) -> None:
        self.kind = design.partition("-")[0]
        self.step, self.env, self.dice = step, env, dice
        self.kills = 0
        self.stopping = threading.Event()
        self.running: dict[str, subprocess.Popen[bytes]] = {}
        self.lock = threading.Lock()
        for part in PARTS[self.kind]:
            self._start(part)
        self.threads = [threading.Thread(target=self._watch)]
        if step in FROM_OUTSIDE:
            self.threads.append(threading.Thread(target=self._kill_from_outside))
        for thread in self.threads:
            thread.start()

    def _start(self, part: str) -> None:
        command = [sys.executable, "-m", "crash.launch", f"{self.kind}-{part}"]
        step = STEPS[self.kind].get(self.step)
        if step and step.part == part and self.kills < KILLS:
            command += [self.step, str(self.dice.randint(1, 12))]
        self.running[part] = subprocess.Popen(command, env=self.env, start_new_session=True)

    def _watch(self) -> None:
        while not self.stopping.wait(0.05):
            with self.lock:
                for part, process in self.running.items():
                    if process.poll() is None:
                        continue
                    if process.returncode != -signal.SIGKILL:
                        print(f"{part} ended by itself: {process.returncode}", file=sys.stderr)
                    elif self.step not in FROM_OUTSIDE:
                        self.kills += 1
                    self._start(part)

    def _kill_from_outside(self) -> None:
        for _ in range(KILLS):
            if self.stopping.wait(self.dice.uniform(1, 3)):
                return
            if self.step == "everything":
                with self.lock:
                    for process in self.running.values():
                        kill_session(process)
                    kill_stores("redis", "postgres")
            else:
                kill_stores(self.step)
            self.kills += 1

    def stop(self) -> None:
        self.stopping.set()
        for thread in self.threads:
            thread.join()
        for process in self.running.values():
            kill_session(process)
            process.wait()


def kill_session(process: subprocess.Popen[bytes]) -> None:
    subprocess.run(["pkill", "-KILL", "-s", str(process.pid)], check=False)


def compose(*args: str) -> None:
    command = ["docker", "compose", "-f", "crash/compose.yaml", *args]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    if done.returncode:
        raise NotMeasured(done.stderr)


def kill_stores(*names: str) -> None:
    compose("kill", "-s", "SIGKILL", *names)
    compose("up", "-d", "--wait", *names)


def empty(engine: Engine) -> None:
    Redis.from_url(REDIS).flushall()
    with engine.begin() as connection:
        connection.execute(text(TABLE))
        connection.execute(text("TRUNCATE accounts, simple_events CASCADE"))


def add_account(engine: Engine, urls: Sequence[str], key: str) -> str:
    with Session(engine) as session, session.begin():
        account_id, api_key = create_account(session, "test")
        for url in urls:
            secret = lock(new_secret(), SecretStr(key))
            session.add(Endpoint(account_id=account_id, url=url, secret=secret))
    return api_key


def start_stores(redis_args: str) -> Engine:
    os.environ["REDIS_ARGS"] = redis_args
    compose("up", "-d", "--wait")
    subprocess.run(
        ["alembic", "upgrade", "head"],
        env=os.environ
        | {"RELAY_DATABASE_URL": DATABASE, "RELAY_SECRET_KEY": Fernet.generate_key().decode()},
        check=True,
    )
    return create_engine(DATABASE.replace("://", "+psycopg://"), pool_pre_ping=True)


def send_until(stack: Stack, api_key: str) -> dict[int, float]:
    """Send from eight callers until every kill has happened. Each one retries the same event
    until it hears "accepted", as a careful caller would. Returns when each was accepted."""
    accepted: dict[int, float] = {}
    deadline = time.monotonic() + PATIENCE

    def one(client: httpx2.Client, n: int) -> None:
        event = {"type": "order.paid", "data": {"n": n}}
        headers = {"Authorization": f"Bearer {api_key}", "Idempotency-Key": str(n)}
        while time.monotonic() < deadline + 30:
            with contextlib.suppress(httpx2.HTTPError):
                if client.post(f"{API}/v1/events", json=event, headers=headers).status_code == 202:
                    accepted[n] = time.monotonic()
                    return
            time.sleep(0.1)

    def caller(first: int) -> None:
        with httpx2.Client(timeout=5) as client:
            for n in range(first, 1_000_000, 8):
                if stack.kills >= KILLS and len(accepted) >= AT_LEAST:
                    return
                if time.monotonic() > deadline:
                    return
                one(client, n)
                time.sleep(0.05)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(caller, range(8)))
    if stack.kills < KILLS:
        raise NotMeasured(f"only {stack.kills} of {KILLS} kills happened")
    return accepted


def wait_until_settled(design: str, engine: Engine, receiver: Receiver) -> None:
    deadline = time.monotonic() + PATIENCE
    started = time.monotonic()
    while time.monotonic() < deadline:
        time.sleep(0.2)
        if design == "relay":
            if not count(engine, "SELECT count(*) FROM deliveries WHERE status = 'pending'"):
                return
        elif time.monotonic() - max(receiver.last, started) > QUIET:
            with contextlib.suppress(RedisError):
                redis = Redis.from_url(REDIS)
                if not redis.llen("celery") and not redis.zcard("unacked_index"):
                    return
    if design != "relay":  # the relay's database tells what is waiting; here it would look lost
        raise NotMeasured("still busy when the time was up")


def count(engine: Engine, query: str) -> int:
    with engine.connect() as connection:
        return int(connection.execute(text(query)).scalar_one())


@contextlib.contextmanager
def running(stack: Stack) -> Iterator[None]:
    try:
        yield
    finally:
        stack.stop()


def run(design: str, step: str, seed: int, engine: Engine) -> Result:
    receiver, key = Receiver(), Fernet.generate_key().decode()
    empty(engine)
    api_key = add_account(engine, [receiver.url], key)
    env = os.environ | {
        "RELAY_DATABASE_URL": DATABASE,
        "RELAY_REDIS_URL": REDIS,
        "RELAY_SECRET_KEY": key,
        "RELAY_ALLOWED_NETWORKS": "127.0.0.1/32",
        # Everything the design waits for, made short: the real times are minutes.
        "RELAY_RETRY_DELAYS": json.dumps([0.5] * 19),
        "RELAY_SEND_TIMEOUT": "1",
        "RELAY_SEND_LEASE": "3",
        "RELAY_QUEUE_LEASE": "3",
        "RELAY_POLL_SECONDS": "0.05",
        "RELAY_REQUEST_RATE": "1000000",  # all the events come from one account
        "SIMPLE_DATABASE_URL": DATABASE.replace("://", "+psycopg://"),
        "SIMPLE_REDIS_URL": REDIS,
        "SIMPLE_RECEIVER": receiver.url,
        "SIMPLE_LATE_ACKS": "1" if design == "simple-late-acks" else "0",
    }
    stack = Stack(design, step, env, random.Random(f"{step} {seed}"))
    with running(stack):
        accepted = send_until(stack, api_key)
        wait_until_settled(design, engine, receiver)
    receiver.server.shutdown()
    arrivals = {n: receiver.arrivals[n] for n in accepted if receiver.arrivals.get(n)}
    missing = set(accepted) - set(arrivals)
    waiting = 0
    if design == "relay" and missing:
        query = (
            "SELECT (e.body::json->'data'->>'n')::int FROM deliveries d JOIN events e"
            " ON e.id = d.event_id WHERE d.status <> 'delivered'"
        )
        with engine.connect() as connection:
            waiting = len(missing & set(connection.execute(text(query)).scalars()))
    kind = design.partition("-")[0]
    known = STEPS[kind].get(step)
    return Result(
        design=design,
        step=step,
        meaning=known.meaning if known else FROM_OUTSIDE[step],
        seed=seed,
        kills=stack.kills,
        accepted=len(accepted),
        lost=len(missing) - waiting,
        waiting=waiting,
        repeated=sum(len(times) > 1 for times in arrivals.values()),
        handled_twice=sum(len({id for _, id in times}) > 1 for times in arrivals.values()),
        slowest=round(max(times[0][0] - accepted[n] for n, times in arrivals.items()), 1),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("design", choices=["relay", "simple", "simple-late-acks"])
    parser.add_argument("--only", default="", help="steps that start with this")
    parser.add_argument("--seeds", type=int, default=1)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    # As each design's own setup has it: nothing on disk for the relay, the defaults for the other.
    engine = start_stores(NOTHING_ON_DISK if args.design == "relay" else "")
    steps = [
        step
        for step in [*STEPS[args.design.partition("-")[0]], *FROM_OUTSIDE]
        if step.startswith(tuple(args.only.split(",")))
    ]
    results, broken = [], 0
    for step in steps:
        for seed in range(args.seeds):
            try:
                result = run(args.design, step, seed, engine)
            except (NotMeasured, SQLAlchemyError, RedisError) as error:
                print(f"{step} {seed}: not measured: {error}", file=sys.stderr)
                broken += 1
                continue
            print(json.dumps(asdict(result)), flush=True)
            results.append(asdict(result))
    if args.out:
        args.out.write_text(json.dumps(results), encoding="utf-8")
    bad = args.design == "relay" and any(
        r["lost"] or r["waiting"] or r["handled_twice"] for r in results
    )
    return 1 if broken or bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
