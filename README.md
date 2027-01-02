# webhook-relay

Sends webhooks and doesn't lose them. When something happens in your app, you hand the event over once, and this service gets it to every address that asked for it, even if a server crashes halfway.

Services like this already exist ([Svix](https://github.com/svix/svix-webhooks), [Convoy](https://github.com/frain-dev/convoy), [Outpost](https://github.com/hookdeck/outpost)). This one is about proof: a crash test anyone can rerun that counts lost and repeated events, and a list of attacks on the address check with the result of each.

| Question | Result |
|---|---|
| Kill any part, 300 times in all. How many of 60,847 accepted events are lost? | [0](docs/CRASHES.md). 81 arrived more than once, always with the same id |
| The same test on the usual simple design, 200 kills | [205 of 32,526 lost](docs/CRASHES.md). The number changes a lot from run to run: 1,259 in the one before |
| One account's receivers all hang. How long do another account's events take? | [95% arrive within 114 ms](docs/SPEED.md). Without the limits, none arrive within a minute |
| How many of 50 known tricks reach an internal address? | [0](docs/ATTACKS.md) |

![A failed delivery opened in the dashboard: eight tries, each refused with "no public address", and a button to send it again](docs/dashboard.png)

**Status:** all the parts work. What's left is a last check of everything together.

| Step | |
|---|---|
| Accept an event and save it safely | done |
| Send, retry, park what keeps failing | done |
| Sign requests, block internal addresses | done |
| Crash test and results | done |
| Limits per account, speed run | done |
| Dashboard | done |
| Last check | next |

## How accepting works

- The API answers "accepted" only after the event and its deliveries are saved together.
- Every event needs an `Idempotency-Key`. Sending it again with the same key is safe: you get the first event back, not a second one.
- If the database can't be reached you get a 503, never a false "accepted".

## How sending works

- A dispatcher finds what is due and queues it in Redis. Celery workers send it. PostgreSQL keeps the only record of what's left, so Redis can be wiped without losing an event.
- Whoever has a delivery has it for a limited time. If that worker dies, the time runs out and someone else picks it up.
- Ten tries over about three days, with growing waits. `Retry-After` is respected, and `410 Gone` turns the endpoint off.
- A try is cut off after 15 seconds, even if the receiver keeps sending one byte at a time.
- After the last try the delivery is parked as failed, with the reason. `POST /v1/deliveries/{id}/resend` starts it over.

## How accounts are kept apart

- An account sees only its own events, deliveries and endpoints. A test tries every route of the API with another account's ids.
- At most 4 deliveries of one endpoint and 8 of one account are being sent at a time, and accounts take turns. With the 16 workers it starts with, one account whose receivers all hang leaves half of them free. Two such accounts don't, so run more workers if you have many customers.
- 50 requests a second for each account, 100 in a burst, then `429` with `Retry-After`. That's per API process.
- 20 endpoints can be on at a time.
- An endpoint where nothing has arrived for five days is turned off. `GET /v1/endpoints` shows since when it has been failing.

Each of these numbers is a setting in [settings.py](src/relay/settings.py).

## How signing works

- Every request is signed the [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks) way, so receivers can check it with a library that already exists. The signature covers the id, the time and the exact body.
- Each endpoint has its own secret. You see it once, when you add the endpoint. It's stored encrypted, with a key that isn't in the database.
- Lost or leaked? `POST /v1/endpoints/{id}/secret` gives a new one and stops the old one at once. Events the receiver refuses until it has the new one are tried again, signed with the new one.

## Which addresses it calls

Only public ones. The name is looked up once, every answer is checked, and the connection goes to exactly that address, with the certificate still checked against the name. Redirects aren't followed. [docs/ATTACKS.md](docs/ATTACKS.md) has each trick with its result, next to two ordinary senders: 14 of the 50 get past the check most examples use.

A name that doesn't exist and a name that points inside give the same error, `no public address`, so nobody can use it to find out which internal names exist.

For a receiver on your own machine or network, list its network in `RELAY_ALLOWED_NETWORKS`.

## The dashboard

Open `http://localhost:8000` and paste the API key. You see each delivery with every try and its answer, send failed ones again, and manage endpoints and their secrets. It refreshes every five seconds while you look at it.

The key stays in the page's memory and is never stored, so a reload asks for it again. The page only loads files from its own server. Put HTTPS in front before using it from another machine.

The design, decisions and threat model are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quick start

Needs Docker.

```bash
echo "RELAY_SECRET_KEY=$(openssl rand -base64 32 | tr '+/' '-_')" > .env   # encrypts the signing secrets
docker compose up -d --build --wait
docker compose exec api python -m relay.accounts demo        # prints an API key once

curl -X POST localhost:8000/v1/endpoints -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"url": "http://receiver:9000/"}'   # shows the secret once
```

Now start [a small receiver](examples/receiver.py) with that secret. It checks signatures, fails twice, then takes the event, and drops repeats by their id.

```bash
WEBHOOK_SECRET=whsec_... docker compose --profile demo up -d receiver

curl -X POST localhost:8000/v1/events -H "Authorization: Bearer $KEY" \
  -H "Idempotency-Key: order-1001-paid" -H "Content-Type: application/json" \
  -d '{"type": "order.paid", "data": {"order": 1001}}'

curl "localhost:8000/v1/deliveries" -H "Authorization: Bearer $KEY"
```

Or open `http://localhost:8000` with the same key. The first retry comes after about 5 seconds and the second after about 5 minutes. For quicker ones, start it with `RELAY_RETRY_DELAYS='[1, 1, 1]'`.

## Tests

The tests run against a real PostgreSQL and Redis, in CI on every push. To run them yourself, install [uv](https://docs.astral.sh/uv/), point `RELAY_TEST_DATABASE_URL` at an empty database whose name ends in `_test` (the tests wipe it) and `RELAY_TEST_REDIS_URL` at a Redis with nothing in it. Without them, those tests are skipped.

CI also starts everything with Docker, stops Redis and PostgreSQL while events are on their way, and tries to make it call its own containers and the cloud metadata address: [ci/end_to_end.sh](ci/end_to_end.sh). Another job goes through the [dashboard in a real browser](web/e2e/story.spec.ts), with accessibility checks in light and dark. Only Chromium so far.

```bash
uv run pytest
cd web && npm ci && npm test     # the page, with Node 22
```

The crash test and the speed run are separate: [docs/CRASHES.md](docs/CRASHES.md) and [docs/SPEED.md](docs/SPEED.md).

## Limitations

- An event can arrive twice, as with any service like this. It carries the same id, so the receiver can drop the repeat. Order isn't promised.
- If PostgreSQL's disk is lost, so are the events.
- One endpoint gets about 35 events a second with the default limits. More than that waits.
- After a crash, an endpoint whose four places were all taken waits one to two minutes until they're free again.
- Nothing limits how much an account can have waiting, and old events are never deleted. Watch the disk.
- If `RELAY_SECRET_KEY` is lost, every endpoint needs a new signing secret. There's no way yet to change the key and keep the secrets.
- The address check knows addresses that are internal for everyone. If your own servers have public addresses, block those in the firewall too.
- On a network that only has IPv6, receivers that only have IPv4 can't be reached: the translated addresses it would use are refused.

## License

MIT
