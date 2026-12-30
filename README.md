# webhook-relay

Sends webhooks and doesn't lose them. When something happens in your app, you hand the event over once, and this service gets it to every address that asked for it, even if a server crashes halfway.

Services like this already exist ([Svix](https://github.com/svix/svix-webhooks), [Convoy](https://github.com/frain-dev/convoy), [Outpost](https://github.com/hookdeck/outpost)). This one is about proof: a crash test anyone can rerun that counts lost and repeated events, and a list of attacks on the address check with the result of each.

**Status:** being built. It accepts and saves events. It doesn't send them yet.

| Step | |
|---|---|
| Accept an event and save it safely | done |
| Send, retry, park what keeps failing | next |
| Sign requests, block internal addresses | |
| Crash test and results | |
| Dashboard | |

## How accepting works

- The API answers "accepted" only after the event and its deliveries are saved together.
- Every event needs an `Idempotency-Key`. Sending it again with the same key is safe: you get the first event back, not a second one.
- If the database can't be reached you get a 503, never a false "accepted".

The design, decisions and threat model are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quick start

Needs Python 3.12, [uv](https://docs.astral.sh/uv/) and Docker.

```bash
cp .env.example .env
docker compose up -d --wait
uv sync
uv run alembic upgrade head
uv run python -m relay.accounts demo        # prints an API key once
uv run uvicorn --factory relay.api:create_app
```

```bash
curl -X POST localhost:8000/v1/endpoints -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" -d '{"url": "https://example.com/hook"}'

curl -X POST localhost:8000/v1/events -H "Authorization: Bearer $KEY" \
  -H "Idempotency-Key: order-1001-paid" -H "Content-Type: application/json" \
  -d '{"type": "order.paid", "data": {"order": 1001}}'
```

## Tests

The tests run against a real PostgreSQL, in CI on every push. To run them yourself, point `RELAY_TEST_DATABASE_URL` at an empty database whose name ends in `_test`; the tests wipe it. Without it, only the tests that need no database run.

```bash
uv run pytest
```

## Limitations

- An event can arrive twice, as with any service like this. It will carry the same id, so the receiver can drop the repeat. Order isn't promised.
- If PostgreSQL's disk is lost, so are the events.

## License

MIT
