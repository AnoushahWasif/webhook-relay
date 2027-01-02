"""Starts one part, set to be killed at a chosen step: python -m crash.launch PART [STEP COUNT]

The step is a function of the real program, wrapped from here, so the program has no test code in
it. SIGKILL can't be caught: nothing gets to clean up, as when a machine loses power.
"""

import os
import signal
import sys
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any

import uvicorn


@dataclass(frozen=True)
class Step:
    part: str
    module: str
    function: str
    when: str  # "before" or "after" the call
    meaning: str


STEPS = {
    "relay": {
        "api-saving": Step("api", "relay.api", "accept", "after", "event written, not committed"),
        "api-saved": Step(
            "api", "sqlalchemy.orm", "Session.commit", "after", "event saved, caller not told"
        ),
        "dispatcher-taking": Step(
            "dispatcher", "relay.dispatcher", "claim_due", "after", "work taken, not committed"
        ),
        "dispatcher-taken": Step(
            "dispatcher", "relay.queue", "Queue.publish", "before", "work taken, not in Redis yet"
        ),
        "dispatcher-queued": Step(
            "dispatcher", "relay.queue", "Queue.publish", "after", "part of a batch in Redis"
        ),
        "worker-received": Step(
            "worker", "relay.worker", "deliver", "before", "job out of Redis, nothing saved"
        ),
        "worker-sending": Step(
            "worker", "relay.worker_tasks", "send", "before", "try started, nothing sent"
        ),
        "worker-sent": Step(
            "worker", "relay.worker_tasks", "send", "after", "receiver has it, not saved"
        ),
        "worker-done": Step("worker", "relay.worker", "deliver", "after", "result saved"),
    },
    "simple": {
        "api-saved": Step("api", "crash.simple", "save", "after", "event saved, not queued"),
        "api-queued": Step("api", "crash.simple", "enqueue", "after", "queued, caller not told"),
        "worker-sending": Step(
            "worker", "crash.simple", "httpx2.post", "before", "job out of Redis, nothing sent"
        ),
        "worker-sent": Step(
            "worker", "crash.simple", "httpx2.post", "after", "receiver has it, not saved"
        ),
        "worker-done": Step(
            "worker", "crash.simple", "mark_delivered", "after", "result saved, job not finished"
        ),
    },
}


def die() -> None:
    """Take the whole session along, so a worker's parent and siblings go too."""
    session = os.getsid(0)
    for pid in sorted(int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit()):
        try:
            if pid != os.getpid() and os.getsid(pid) == session:
                os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    os.kill(os.getpid(), signal.SIGKILL)


def arm(step: Step, count: int) -> None:
    owner: Any = import_module(step.module)
    *path, name = step.function.split(".")
    for part in path:
        owner = getattr(owner, part)
    real: Callable[..., Any] = getattr(owner, name)
    calls = 0

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if step.when == "before" and calls >= count:
            die()
        result = real(*args, **kwargs)
        # A dispatcher with nothing to do still asks. That isn't the moment meant here.
        if step.when == "after" and calls >= count and result != []:
            die()
        return result

    setattr(owner, name, wrapped)


WORKERS = os.environ.get("WORKERS", "4")
WORKER = ["worker", "--loglevel", "WARNING", "--concurrency", WORKERS, "--without-gossip"]
WORKER += ["--without-mingle"]


def start(part: str) -> None:
    design, _, role = part.partition("-")
    if role == "api":
        app = "relay.api:create_app" if design == "relay" else "crash.simple:api"
        uvicorn.run(app, factory=design == "relay", port=8100, log_level="warning")
    elif role == "dispatcher":
        import_module("relay.dispatcher").main()
    elif design == "relay":
        import_module("relay.worker").app.worker_main(WORKER)
    else:
        import_module("crash.simple").celery.worker_main(WORKER)


if __name__ == "__main__":
    part = sys.argv[1]
    if len(sys.argv) > 2:
        arm(STEPS[part.partition("-")[0]][sys.argv[2]], int(sys.argv[3]))
    start(part)
