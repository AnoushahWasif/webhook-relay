#!/usr/bin/env bash
# Sends events through the running compose stack and takes Redis and PostgreSQL away on the way.
set -euo pipefail

api=localhost:8000
key=$(docker compose exec -T api python -m relay.accounts demo | sed -n 's/^key *//p')
auth="Authorization: Bearer $key"

post() { curl -s -w '\n%{http_code}' "$api$1" -H "$auth" -H "Content-Type: application/json" "${@:2}"; }

send() { # KEY: prints the event id
  local answer
  answer=$(post /v1/events -H "Idempotency-Key: $1" -d '{"type": "order.paid", "data": {"order": 1001}}')
  [[ $answer == *$'\n202' ]] || { echo "$1: $answer" >&2; return 1; }
  head -1 <<< "$answer" | jq -r .id
}

arrives() { # EVENT_ID
  for _ in $(seq 60); do
    if [[ $(curl -s "$api/v1/events/$1" -H "$auth" | jq -r '.deliveries[].status') == delivered ]]; then
      return
    fi
    sleep 1
  done
  curl -s "$api/v1/events/$1" -H "$auth"
  return 1
}

WEBHOOK_SECRET=$(post /v1/endpoints -d '{"url": "http://receiver:9000/"}' | head -1 | jq -r .secret)
export WEBHOOK_SECRET
docker compose --profile demo up -d receiver
curl -sf --retry 30 --retry-all-errors --retry-delay 1 localhost:9000 > /dev/null

echo "== the receiver fails twice, then takes it"
first=$(send one)
[[ $(send one) == "$first" ]]
arrives "$first"
curl -s "$api/v1/events/$first" -H "$auth" | jq -e '.deliveries[0].attempts == 3'

echo "== Redis is away when the event comes in"
docker compose stop redis
second=$(send two)
docker compose start redis
arrives "$second"

echo "== PostgreSQL is away: refused, then accepted"
docker compose stop postgres
[[ $(post /v1/events -H "Idempotency-Key: three" -d '{"type": "a", "data": {}}') == *$'\n503' ]]
docker compose start postgres
curl -sf --retry 30 --retry-all-errors --retry-delay 1 "$api/health" > /dev/null
third=$(send three)
arrives "$third"

echo "== the receiver refuses what isn't signed"
[[ $(curl -s -o /dev/null -w '%{http_code}' localhost:9000 -H "Webhook-Id: fake" -d '{"type": "a"}') == 401 ]]

echo "== every event was handled once"
curl -s localhost:9000 | tee /dev/stderr | jq -e '.handled | length == 3 and all(. == 1)'

echo "== the other containers and the metadata address can't be reached"
key=$(docker compose exec -T api python -m relay.accounts attacker | sed -n 's/^key *//p')
auth="Authorization: Bearer $key"
for url in http://169.254.169.254/ http://168.63.129.16/ http://127.0.0.1:8000/ 'http://[::1]:8000/'; do
  [[ $(post /v1/endpoints -d "{\"url\": \"$url\"}") == *$'\n422' ]]
done
targets=(http://api:8000/ http://postgres:5432/ http://redis:6379/ http://localhost:8000/)
for url in "${targets[@]}"; do
  [[ $(post /v1/endpoints -d "{\"url\": \"$url\"}") == *$'\n201' ]]
done
send attack > /dev/null
for _ in $(seq 60); do
  parked=$(curl -s "$api/v1/deliveries?status=failed" -H "$auth")
  if (( $(jq length <<< "$parked") == ${#targets[@]} )); then break; fi
  sleep 1
done
jq -e --argjson n "${#targets[@]}" \
  'length == $n and all(.last_error == "no public address")' <<< "$parked"
