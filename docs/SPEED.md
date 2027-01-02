# Speed run

How fast is it, and can one customer slow down the others?

Measured on 2 January 2027 in [this run](https://github.com/AnoushahWasif/webhook-relay/actions/runs/53303506332), on five of GitHub's machines with 4 cores each.

| | Median | Lowest to highest |
|---|---|---|
| **20 accounts, as fast as 16 callers can send** | | |
| Accepted | 133 a second | 108 to 196 |
| Arrived at the receiver | 120 a second | 107 to 194 |
| The API's answer, half within | 108 ms | 78 to 138 ms |
| The API's answer, 99% within | 358 ms | 164 to 600 ms |
| **50 events a second, from 20 accounts** | | |
| Half arrived within | 79 ms | 70 to 84 ms |
| 95% arrived within | 183 ms | 115 to 226 ms |
| **One account with one endpoint** | | |
| Arrived | 35 a second | 34 to 36 |

PostgreSQL, Redis, the relay, the callers and the receiver all shared one machine, so this isn't what the relay could do alone. It's one API process, one dispatcher and 16 workers, with the default settings except the request limit, which is off because a few callers stand in for many.

## A bad neighbour

One account has 200 deliveries waiting for receivers that take the request and never answer. Each one keeps a worker busy until the cut-off after 15 seconds. Another account sends five events a second to a receiver that works.

| The second account's events | With the limits | Without |
|---|---|---|
| Half arrived within | 66 ms | over a minute |
| 95% arrived within | 114 ms | over a minute |
| Arrived within a minute | 100% | 0% |

It was the same on all five machines, and [a second round](https://github.com/AnoushahWasif/webhook-relay/actions/runs/53304886175) gave 115 ms. The bad account can have 8 of the 16 workers, so the other 8 stay free. **Two such accounts can take all 16.** Then the others do wait, until there are more workers.

"Without" is the same code with both limits set to a million. The bad account's 200 deliveries came first there, and take about three minutes to hang.

## Finding work with a big backlog

200,000 deliveries waiting, and how long the dispatcher's query takes to pick the next 100:

| | Median | Lowest to highest |
|---|---|---|
| For 50 endpoints | 6 ms | 4 to 7 ms |
| For 10,000 endpoints | 124 ms | 99 to 166 ms |

It depends on how many endpoints have something waiting, not on how much is waiting. Endpoints with nothing to send cost nothing.

## Where it's slow

- **One endpoint gets about 35 events a second.** It has four places, and the dispatcher looks for work every 0.1 seconds. An account may send 50 a second, so one that keeps that up for a single endpoint builds a backlog. `RELAY_ENDPOINT_LIMIT` raises it, for every endpoint alike.
- **More dispatchers don't make it faster.** They pick the same deliveries, and all but one find them taken. A second one is a spare.

## Run it yourself

Needs Linux, Docker and [uv](https://docs.astral.sh/uv/), and takes about three minutes.

```bash
uv run python -m crash.speed
```
