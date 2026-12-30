# webhook-relay

Sends webhooks and doesn't lose them. When something happens in your app, you hand the event over once, and this service gets it to every address that asked for it, even if a server crashes halfway.

Services like this already exist ([Svix](https://github.com/svix/svix-webhooks), [Convoy](https://github.com/frain-dev/convoy), [Outpost](https://github.com/hookdeck/outpost)). This one is about proof: a crash test anyone can rerun that counts lost and repeated events, and a list of attacks on the address check with the result of each.

**Status:** being built. It accepts, saves, sends and retries. **Don't run it where others can add endpoints yet:** it doesn't check for internal addresses, and requests aren't signed. Both are next.

| Step | |
|---|---|
| Accept an event and save it safely | done |
| Send, retry, park what keeps failing | done |
| Sign requests, block internal addresses | next |
| Crash test and results | |
| Dashboard | |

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

The design, decisions and threat model are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quick start

Needs Docker.

```bash
docker compose --profile demo up -d --build --wait
docker compose exec api python -m relay.accounts demo        # prints an API key once
```

`--profile demo` adds [a small receiver](examples/receiver.py) that fails twice, then takes the event, and drops repeats by their id.

```bash
curl -X POST localhost:8000/v1/endpoints -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"url": "http://receiver:9000/"}'

curl -X POST localhost:8000/v1/events -H "Authorization: Bearer $KEY" \
  -H "Idempotency-Key: order-1001-paid" -H "Content-Type: application/json" \
  -d '{"type": "order.paid", "data": {"order": 1001}}'

curl "localhost:8000/v1/deliveries" -H "Authorization: Bearer $KEY"
```

The first retry comes after about 5 seconds and the second after about 5 minutes. For quicker ones, start it with `RELAY_RETRY_DELAYS='[1, 1, 1]'`.

## Tests

The tests run against a real PostgreSQL and Redis, in CI on every push. To run them yourself, install [uv](https://docs.astral.sh/uv/), point `RELAY_TEST_DATABASE_URL` at an empty database whose name ends in `_test` (the tests wipe it) and `RELAY_TEST_REDIS_URL` at a Redis with nothing in it. Without them, those tests are skipped.

CI also starts everything with Docker and stops Redis and PostgreSQL while events are on their way: [ci/end_to_end.sh](ci/end_to_end.sh).

```bash
uv run pytest
```

## Limitations

- An event can arrive twice, as with any service like this. It will carry the same id, so the receiver can drop the repeat. Order isn't promised.
- If PostgreSQL's disk is lost, so are the events.

## License

MIT
