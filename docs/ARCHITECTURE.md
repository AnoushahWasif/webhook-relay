# Architecture

## Context

When something happens in one app (an order is paid), it tells other apps by calling a web address they gave it. That call is a webhook. It goes wrong in two ways: the message gets lost when a server crashes at the wrong moment, or an attacker gives an address that points inside the company's own network.

**The questions it answers with numbers:**
1. Kill any part of the system at any step, many times. How many accepted events are lost, and how many arrive twice?
2. Of a list of known tricks for reaching an internal address, how many get through?

## What exists already (READMEs and GitHub search, 30 Dec 2026, code not run)

| Tool | Note |
|---|---|
| [Svix](https://github.com/svix/svix-webhooks) (MIT, Rust, about 3,500 stars) | The well-known one. Blocks internal addresses by default |
| [Convoy](https://github.com/frain-dev/convoy) (Go, about 2,900 stars) | Retries, circuit breaking, dashboard |
| [Outpost](https://github.com/hookdeck/outpost) (Apache-2.0, Go, about 1,100 stars) | Promises at-least-once delivery |
| Practice projects | A search for "webhook delivery fastapi celery" finds 40 repos |

A webhook sender on this stack is **not new**. What this one adds is the proof: a crash test anyone can rerun, the same test run on the usual simple design for comparison, and a published attack list.

## What "never lost" means here

- **Lost:** the API said "accepted", and the event neither arrived nor is waiting in the failed list. Target: 0.
- **Repeated:** can't be 0 for any system like this. If the worker dies after the receiver got the event but before saving that, it has to send again. The repeat carries the same id, so the receiver can drop it. The project measures how often, and ships a small receiver that drops them.

## Components

```mermaid
flowchart LR
    C[Your app] -->|event + idempotency key| A[FastAPI]
    A -->|event and deliveries,<br/>one transaction| P[(PostgreSQL<br/>the only source of truth)]
    P --> D[Dispatcher<br/>finds what is due]
    D --> R[(Redis)]
    R --> W[Celery workers]
    W -->|signed request| G[Address check]
    G --> E[Receiver]
    W -->|result of each try| P
    U[React dashboard] -->|same API, same key| A
```

| Part | What it does |
|---|---|
| API | Accepts an event, saves it, then says "accepted". The same idempotency key twice gives the same event |
| Dispatcher | Picks up due deliveries and lends each to a worker for a limited time. If the worker dies, the loan runs out and it's sent again |
| Workers | Sign, check the address, send, save the result. Wait longer after each failure, with some randomness, and respect `Retry-After` |
| Failed list | After the last try a delivery is parked with its reason, and can be sent again by hand |
| Address check | Looks the name up once and opens the connection to the address it checked |
| Dashboard | Events, each try with its answer, endpoints and their health, failed list with a resend button |
| Crash test | Kills the API, dispatcher, a worker, Redis or PostgreSQL at chosen steps, restarts it, then counts |

Redis only carries work. Wiping it completely loses nothing, and the crash test does exactly that.

## Accepting an event

1. The caller sends the event with an `Idempotency-Key` header. It's required: without one, a caller that timed out can't retry safely.
2. The event and one delivery per endpoint are saved in one transaction. Only after the commit does the API answer 202.
3. The same key again gives the same event back. The same key with a different body is refused (409), because one of the two would otherwise be dropped without anyone noticing.
4. If the database can't be reached, or the connection drops during the commit, the answer is 503. The caller doesn't know if it was saved, so it retries with the same key.

The exact text that will be sent is built once and stored as text, not `jsonb`: `jsonb` reorders keys, and a signature covers exact bytes.

Every event goes to every active endpoint of the account that sent it. An endpoint added later doesn't get older events.

Each account gets 50 requests a second and API process, with bursts of 100, and a 429 with `Retry-After` beyond that. Counting them in Redis would give one exact limit, but then events couldn't be accepted without Redis. An account can have 20 endpoints on at a time, because every event goes to each of them.

## Sending a delivery

```mermaid
stateDiagram-v2
    [*] --> pending: event accepted
    pending --> pending: queued or being sent,<br/>due again when the time is up
    pending --> pending: try failed, wait longer
    pending --> delivered: 2xx
    pending --> failed: last try failed, 410,<br/>or the endpoint is off
    failed --> pending: resend
    failed --> delivered: a late 2xx comes in
```

- **There is no "sending" state.** Taking a delivery moves its due time forward and gives it a new random claim. If the taker dies, it becomes due again by itself, so nothing has to notice the crash.
- **The claim changes hands** from dispatcher to worker. A job that Redis delivers twice, or that turns up late, holds an old claim and is dropped without sending.
- **A late success counts, a late failure doesn't.** If a worker was given up on but the receiver did take the event, the delivery is delivered. Its failure would only disturb the try that replaced it.
- **A worker that dies uses up a try.** Otherwise an event that crashes its worker would be sent forever. If it was the last try, the delivery is parked with that reason.
- **A worker never waits for Redis to confirm a finished job.** Kombu does, and a worker whose slots were all taken when Redis died never asked for work again. The crash test found this. See `SlotsComeBack` in [queue.py](../src/relay/queue.py).
- **A result that can't be saved is tried again** until the lease is almost over, so a short PostgreSQL outage doesn't cause a repeat. Each try has its own id, so saving it twice counts once.
- **Redis is kept short.** The dispatcher stops at 1,000 waiting jobs. A longer queue would only hold jobs whose time runs out while they wait.
- **Endpoints and accounts take turns.** At most 4 deliveries of one endpoint and 8 of one account are handed out at a time. With 16 workers, an account whose receivers all hang until the cut-off still leaves half of them to the others. Two such accounts can fill all 16, so run more workers if you have many customers. The query is `CLAIM` in [deliveries.py](../src/relay/deliveries.py).
- **A place held by a dead worker is free again when its time is up**, so after a crash an endpoint with all four places taken waits up to two minutes. Its events are safe meanwhile.
- **An endpoint where nothing has arrived for five days is turned off**, but only when one of its events has also used up every try. Without that second rule, one failure after a quiet month would do it. What was still waiting for it is parked and can be sent again. Turning it back on starts the count over.
- **The receiver's answer is kept as a status code only.** Storing its text would let someone point an endpoint at an internal page and read it in the dashboard.

## Signing

The headers are those of Standard Webhooks: `Webhook-Id`, `Webhook-Timestamp`, and `Webhook-Signature` with an HMAC-SHA256 over `id.timestamp.body`. Every try is signed again with the current time, because receivers refuse old timestamps.

- **Secrets are encrypted, not hashed.** An API key is only compared, so a hash is enough. A signing secret has to be used. The key is a setting, so a copy of the database alone can't sign anything.
- **A new secret replaces the old one at once.** Two valid secrets for a while would be smoother, but a leaked one would keep working. Nothing is lost in between: what the receiver refuses is tried again and signed with the new one.
- **If the secret can't be decrypted, nothing is sent.** It counts as a failed try, which leaves about three days to put the right key back.

## Address check

It sits at the last step, where the connection is opened, so nothing before it has to be trusted to read the address the same way.

1. Look the name up once.
2. Refuse if any answer isn't public. A real receiver has no reason to mix public and internal ones.
3. Connect to the first of those addresses, or the next two if it fails. The name isn't looked up again.
4. TLS checks the certificate against the name, as usual. Redirects aren't followed.

**What counts as public:** Python's `is_global` isn't enough. It accepts Azure's internal platform address and several IPv6 forms with an IPv4 address inside, like `::127.0.0.1`. So IPv6 outside `2000::/3` is refused, along with the tunnel ranges and a few special ones in [addresses.py](../src/relay/addresses.py).

**What an attacker learns:** a missing name and an internal one give the same words. The time it took can still differ a little.

An address typed as numbers is also refused when it's added, for a quick answer. Names aren't: what they point to can change later.

## Dashboard

A React page that uses the same API and the same keys as everyone else, so it can't see or do anything a key can't. The API serves it, so there's no second address to allow.

- **The key is only in memory.** In the browser's storage it would outlive the visit, and any script that got in could read it later. The price is pasting it again after a reload.
- **Other people's text is never HTML.** Event types, addresses and errors are shown as text. A content security policy is the second lock: only the page's own files run.
- **It asks every five seconds** instead of keeping a connection open. That's simpler, and at most two requests each time.
- **Pages start at a delivery, not at a number,** so new events don't shift what you're reading.

## Measuring it

| Test | How |
|---|---|
| Crash test | Every kill point, many events each, fixed random seeds. Lost, repeated and time to recover, per kill point |
| Comparison | Same test on the common simple design: save the event, then hand it straight to Celery |
| Attack list | Internal IPs in odd formats, IPv6, redirects to internal addresses, a name that changes its answer after the check, cloud metadata addresses |
| Speed | Events per second and delay, with the machine size beside it. One account whose receivers all hang, with the limits and without |

The comparison is code I wrote, kept simple and fair: [crash/simple.py](../crash/simple.py). How the crash test works and what it found: [CRASHES.md](CRASHES.md). Speed, and what a bad neighbour does: [SPEED.md](SPEED.md).

## Decisions

| Decision | Choice | Why |
|---|---|---|
| Stack | Python 3.12, FastAPI, Celery, Redis, PostgreSQL; React, TypeScript | PostgreSQL transactions carry the guarantee; Celery and Redis only move work |
| Message format | [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks) | Receivers can use libraries that already exist |
| Address check | Look up the name once, check every answer, connect to that exact IP, follow no redirects | Checking first and looking up again later is the hole |
| Where it runs | Tests and crash runs on GitHub Actions | Anyone can rerun them, and Celery doesn't support Windows |
| Hosting | None, no public demo | A public live demo would let strangers send requests from it |

## Threat model (STRIDE)

| Threat | Example | Answer |
|---|---|---|
| Spoofing | Someone fakes an event to the receiver | Every request is signed, with a timestamp against replays |
| Tampering | A changed body | The signature covers id, time and body |
| Repudiation | "You never sent it" | Every try is saved with time and answer |
| Information disclosure, page | Markup in an event type runs in the dashboard and takes the API key | Shown as text only, a strict content security policy, the key is never stored |
| Information disclosure | One customer reads another's events; secrets in logs | Every query is limited to the owner, tested; API keys stored as hashes, signing secrets encrypted, both shown once |
| Denial of service | One slow receiver holds up everyone | Short timeouts, size limits, a limit per endpoint and per account, endpoints that stay dead are turned off |
| Elevation | An address pointing at the internal network | The address check above, with its attack list in the tests |

## Limits to say out loud

- Repeats can happen. Order isn't promised.
- If PostgreSQL's disk is lost, events are lost. Backups and replicas are out.
- The crash test shows no loss at the points it tries. It isn't a proof for every possible crash.

## Plan

1. Tables, accounts and keys, accept an event
2. Dispatcher, workers, retries, failed list
3. Signing, address check, attack list
4. Crash test and the simple design to compare with
5. Isolation between accounts, limits, speed run
6. Dashboard
7. Results, screenshots
