# Crash test

Kill any part at any step, many times. How many accepted events are lost, and how many arrive twice?

| | Kills | Accepted | Lost | Arrived more than once |
|---|---|---|---|---|
| **webhook-relay** | 300 | 49,520 | **0** | 139 |
| Simple design | 200 | 37,784 | 105 | 75 |
| Simple design with late acks | 200 | 36,820 | 1,785 | 275 |

Measured on 31 December 2026 at commit [87f504f](https://github.com/AnoushahWasif/webhook-relay/commit/87f504f02208f228c36b743cc4fb56a4233b57b5), in [this run](https://github.com/AnoushahWasif/webhook-relay/actions/runs/52956111781) on GitHub's machines. webhook-relay has more kills because it has a dispatcher, which the simple design doesn't.

**Lost** means: the API said "accepted", and the event neither arrived nor is listed as waiting or failed. **Arrived more than once** is allowed: the repeats carry the same id, so the receiver can drop them. In webhook-relay every repeat had the same id. In the simple designs, a caller that gets no answer sends again and makes a second event with another id: 52 and 71 of the repeats were like that.

## How it works

One run starts everything, sends events from eight callers, kills one part five times, starts it again each time, waits until nothing is left to do, and compares what was accepted with what the receiver got.

- **Where it kills:** at a named step, such as "the receiver has it, but that isn't saved yet". A [launcher](../crash/launch.py) wraps the real function from outside, so the program has no test code in it. Redis and PostgreSQL are killed at random moments.
- **How it kills:** SIGKILL for the process and all its children. Nothing gets to clean up.
- **How it counts:** each event has a number. The API's answers and the receiver's list are compared, not what the system says about itself.
- **Five runs per step**, each with its own seed for the dice. A run that is still busy when its time is up counts as not measured and fails the job. None did.

## The simple design

[crash/simple.py](../crash/simple.py), which I wrote for this: save the event, hand it to Celery, answer "accepted". It's the shape most tutorials have. Redis runs with its default settings there. "Late acks" is the usual advice to make it safer: Celery removes a job only when it's done.

- **When a worker dies,** the plain version loses the jobs it had started, because they were already removed from Redis.
- **Late acks help with that, but not fully.** 36 events were still lost in 75 worker kills. The likely reason: Celery takes a job out of Redis and notes it as taken in two separate steps, and a kill in between leaves it nowhere.
- **When Redis dies,** whatever was waiting in it is gone. Its default settings save to disk only now and then.
- **Don't read much into 105 against 1,785.** Nearly all of the second number comes from Redis being killed while many jobs were waiting. Celery's worker also stopped by itself seven times in those runs, six of them with late acks, which let more pile up. Zero or not zero is what counts.
- Writing every change to disk in Redis would lose much less. I didn't test that.

webhook-relay doesn't lose these because Redis isn't where it keeps them. PostgreSQL knows what is still to do, and hands it out again when it isn't reported back in time.

## What the test found in webhook-relay

The first round failed. If Redis died while every job slot of a worker was taken, the worker never asked for work again, even with Redis back: 1,582 of 1,645 accepted events were left waiting. Nothing was lost, but nothing was sent either until someone restarted it. The [fix](https://github.com/AnoushahWasif/webhook-relay/pull/12) is in, and the numbers here are from after it.

## What it doesn't show

- **It isn't a proof** for every possible crash, only for these steps.
- **It isn't a power cut.** The machine's own disk cache survives a kill. PostgreSQL is set to write each accepted event to disk before the answer, but this test doesn't check the disk.
- **The waiting times are short here:** 3 seconds until a dead worker's event is picked up again. By default that is one to two minutes, so "Slowest" would be longer.
- **Five kills in a few seconds** is far more than real life.

## Run it yourself

Needs Linux, Docker and [uv](https://docs.astral.sh/uv/). It uses its own PostgreSQL and Redis containers.

```bash
uv run python -m crash.run relay --only worker     # or: simple, simple-late-acks
```

CI runs each step once for every change to the code, and fails if an accepted event is lost.

## Every step

### webhook-relay

| Killed | Kills | Accepted | Lost | Arrived more than once | Slowest |
|---|---|---|---|---|---|
| API: event written, not committed | 25 | 1,008 | 0 | 0 | 0.5 s |
| API: event saved, caller not told | 25 | 1,019 | 0 | 0 | 0.5 s |
| Dispatcher: work taken, not committed | 25 | 1,771 | 0 | 0 | 1.0 s |
| Dispatcher: work taken, not in Redis yet | 25 | 1,309 | 0 | 0 | 3.7 s |
| Dispatcher: part of a batch in Redis | 25 | 1,368 | 0 | 0 | 3.6 s |
| Worker: job out of Redis, nothing saved | 25 | 4,347 | 0 | 8 | 13.3 s |
| Worker: try started, nothing sent | 25 | 5,663 | 0 | 23 | 16.8 s |
| Worker: receiver has it, not saved | 25 | 5,574 | 0 | 51 | 16.8 s |
| Worker: result saved | 25 | 4,276 | 0 | 11 | 12.3 s |
| Redis killed at a random moment | 25 | 10,580 | 0 | 0 | 13.8 s |
| PostgreSQL killed at a random moment | 25 | 8,452 | 0 | 40 | 12.7 s |
| All of it at once | 25 | 4,153 | 0 | 6 | 8.2 s |
| **Total** | 300 | 49,520 | 0 | 139 | 16.8 s |

### Simple design

| Killed | Kills | Accepted | Lost | Arrived more than once | Slowest |
|---|---|---|---|---|---|
| API: event saved, not queued | 25 | 1,000 | 0 | 0 | 0.4 s |
| API: queued, caller not told | 25 | 1,001 | 0 | 50 | 0.4 s |
| Worker: job out of Redis, nothing sent | 25 | 4,142 | 26 | 4 | 17.2 s |
| Worker: receiver has it, not saved | 25 | 4,172 | 24 | 4 | 17.0 s |
| Worker: result saved, job not finished | 25 | 4,200 | 13 | 1 | 16.9 s |
| Redis killed at a random moment | 25 | 9,196 | 1 | 0 | 1.9 s |
| PostgreSQL killed at a random moment | 25 | 9,912 | 0 | 14 | 0.4 s |
| All of it at once | 25 | 4,161 | 41 | 2 | 0.5 s |
| **Total** | 200 | 37,784 | 105 | 75 | 17.2 s |

### Simple design with late acks

| Killed | Kills | Accepted | Lost | Arrived more than once | Slowest |
|---|---|---|---|---|---|
| API: event saved, not queued | 25 | 1,010 | 0 | 0 | 0.4 s |
| API: queued, caller not told | 25 | 1,012 | 0 | 70 | 0.5 s |
| Worker: job out of Redis, nothing sent | 25 | 3,769 | 14 | 50 | 16.1 s |
| Worker: receiver has it, not saved | 25 | 3,778 | 9 | 64 | 16.1 s |
| Worker: result saved, job not finished | 25 | 3,822 | 13 | 70 | 16.2 s |
| Redis killed at a random moment | 25 | 8,957 | 1,737 | 0 | 2.7 s |
| PostgreSQL killed at a random moment | 25 | 9,609 | 0 | 20 | 0.5 s |
| All of it at once | 25 | 4,863 | 12 | 1 | 0.5 s |
| **Total** | 200 | 36,820 | 1,785 | 275 | 16.2 s |

