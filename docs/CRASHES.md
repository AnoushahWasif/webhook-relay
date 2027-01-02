# Crash test

Kill any part at any step, many times. How many accepted events are lost, and how many arrive twice?

| | Kills | Accepted | Lost | Arrived more than once |
|---|---|---|---|---|
| **webhook-relay** | 300 | 60,847 | **0** | 81 |
| Simple design | 200 | 32,526 | 205 | 102 |
| Simple design with late acks | 200 | 34,371 | 646 | 277 |

Measured on 2 January 2027 with the code of [pull request 23](https://github.com/AnoushahWasif/webhook-relay/pull/23), in [this run](https://github.com/AnoushahWasif/webhook-relay/actions/runs/53304223108) on GitHub's machines. webhook-relay has more kills because it has a dispatcher, which the simple design doesn't.

**Lost** means: the API said "accepted", and the event neither arrived nor is listed as waiting or failed. **Arrived more than once** is allowed: the repeats carry the same id, so the receiver can drop them. In webhook-relay every repeat had the same id. In the simple designs, a caller that gets no answer sends again and makes a second event with another id: 74 and 80 of the repeats were like that.

## How it works

One run starts everything, sends events from eight callers, kills one part five times, starts it again each time, waits until nothing is left to do, and compares what was accepted with what the receiver got.

- **Where it kills:** at a named step, such as "the receiver has it, but that isn't saved yet". A [launcher](../crash/launch.py) wraps the real function from outside, so the program has no test code in it. Redis and PostgreSQL are killed at random moments.
- **How it kills:** SIGKILL for the process and all its children. Nothing gets to clean up.
- **How it counts:** each event has a number. The API's answers and the receiver's list are compared, not what the system says about itself.
- **Five runs per step**, each with its own seed for the dice. A run that is still busy when its time is up counts as not measured and fails the job. None did.

## The simple design

[crash/simple.py](../crash/simple.py), which I wrote for this: save the event, hand it to Celery, answer "accepted". It's the shape most tutorials have. Redis runs with its default settings there. "Late acks" is the usual advice to make it safer: Celery removes a job only when it's done.

- **When a worker dies,** the plain version loses the jobs it had started, because they were already removed from Redis.
- **Late acks help with that, but not fully.** 31 events were still lost in 75 worker kills. The likely reason: Celery takes a job out of Redis and notes it as taken in two separate steps, and a kill in between leaves it nowhere.
- **When Redis dies,** whatever was waiting in it is gone. Its default settings save to disk only now and then.
- **Don't compare the sizes.** In three full runs the plain version lost 105, 1,259 and 205, and the one with late acks 1,785, 552 and 646 ([first](https://github.com/AnoushahWasif/webhook-relay/actions/runs/52956111781), [second](https://github.com/AnoushahWasif/webhook-relay/actions/runs/53124910445), this one). Most of it comes from killing Redis, and depends on how many jobs were waiting in it. Celery's worker also stopped by itself a few times after such a kill, which let more pile up. Zero or not zero is what counts.
- Writing every change to disk in Redis would lose much less. I didn't test that.

webhook-relay doesn't lose these because Redis isn't where it keeps them. PostgreSQL knows what is still to do, and hands it out again when it isn't reported back in time.

## What the test found in webhook-relay

**A worker that went silent.** The first round failed. If Redis died while every job slot of a worker was taken, the worker never asked for work again, even with Redis back: 1,582 of 1,645 accepted events were left waiting. Nothing was lost, but nothing was sent either until someone restarted it. The [fix](https://github.com/AnoushahWasif/webhook-relay/pull/12) is in.

**Repeats that weren't needed.** If PostgreSQL died between a send and saving its result, the worker gave up at once and the event was sent again: 40 repeats in 25 kills. Now it keeps trying to save until just before its time is up: 0 repeats in the same 25 kills. An outage longer than that, about a minute by default, still causes them.

The numbers on this page are from after both fixes.

## What it doesn't show

- **It isn't a proof** for every possible crash, only for these steps.
- **It isn't a power cut.** The machine's own disk cache survives a kill. PostgreSQL is set to write each accepted event to disk before the answer, but this test doesn't check the disk.
- **The waiting times are short here:** 3 seconds until a dead worker's event is picked up again. By default that is one to two minutes, so "Slowest" would be longer.
- **The slowest event got slower,** from 19.8 to 47.6 seconds, when the limits per endpoint came in. A dead worker keeps its places until its time is up, and here every event goes to one endpoint with four places. Other endpoints wouldn't wait for it.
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
| API: event written, not committed | 25 | 1,004 | 0 | 0 | 1.3 s |
| API: event saved, caller not told | 25 | 1,008 | 0 | 0 | 1.3 s |
| Dispatcher: work taken, not committed | 25 | 2,520 | 0 | 0 | 8.6 s |
| Dispatcher: work taken, not in Redis yet | 25 | 3,504 | 0 | 0 | 24.7 s |
| Dispatcher: part of a batch in Redis | 25 | 2,710 | 0 | 0 | 15.2 s |
| Worker: job out of Redis, nothing saved | 25 | 5,499 | 0 | 0 | 34.1 s |
| Worker: try started, nothing sent | 25 | 9,691 | 0 | 5 | 47.5 s |
| Worker: receiver has it, not saved | 25 | 7,418 | 0 | 48 | 47.6 s |
| Worker: result saved | 25 | 5,035 | 0 | 21 | 22.7 s |
| Redis killed at a random moment | 25 | 10,319 | 0 | 0 | 42.7 s |
| PostgreSQL killed at a random moment | 25 | 8,537 | 0 | 0 | 30.0 s |
| All of it at once | 25 | 3,602 | 0 | 7 | 24.6 s |
| **Total** | 300 | 60,847 | 0 | 81 | 47.6 s |

### Simple design

| Killed | Kills | Accepted | Lost | Arrived more than once | Slowest |
|---|---|---|---|---|---|
| API: event saved, not queued | 25 | 1,000 | 0 | 0 | 0.3 s |
| API: queued, caller not told | 25 | 1,002 | 0 | 65 | 0.3 s |
| Worker: job out of Redis, nothing sent | 25 | 2,987 | 31 | 4 | 15.0 s |
| Worker: receiver has it, not saved | 25 | 3,045 | 18 | 4 | 14.9 s |
| Worker: result saved, job not finished | 25 | 3,061 | 14 | 4 | 14.9 s |
| Redis killed at a random moment | 25 | 8,363 | 69 | 0 | 2.1 s |
| PostgreSQL killed at a random moment | 25 | 9,035 | 0 | 16 | 0.5 s |
| All of it at once | 25 | 4,033 | 73 | 9 | 0.6 s |
| **Total** | 200 | 32,526 | 205 | 102 | 15.0 s |

### Simple design with late acks

| Killed | Kills | Accepted | Lost | Arrived more than once | Slowest |
|---|---|---|---|---|---|
| API: event saved, not queued | 25 | 1,004 | 0 | 2 | 0.4 s |
| API: queued, caller not told | 25 | 1,003 | 0 | 73 | 0.4 s |
| Worker: job out of Redis, nothing sent | 25 | 3,070 | 13 | 45 | 15.2 s |
| Worker: receiver has it, not saved | 25 | 3,002 | 7 | 65 | 15.4 s |
| Worker: result saved, job not finished | 25 | 3,209 | 11 | 79 | 14.9 s |
| Redis killed at a random moment | 25 | 9,151 | 560 | 0 | 1.9 s |
| PostgreSQL killed at a random moment | 25 | 9,876 | 0 | 8 | 0.5 s |
| All of it at once | 25 | 4,056 | 55 | 5 | 0.6 s |
| **Total** | 200 | 34,371 | 646 | 277 | 15.4 s |
