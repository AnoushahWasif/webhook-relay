#!/usr/bin/env bash
# Runs the browser tests against the running compose stack, with an account of their own.
set -euo pipefail

RELAY_KEY=$(docker compose exec -T api python -m relay.accounts dashboard | sed -n 's/^key *//p')
echo "::add-mask::$RELAY_KEY"
export RELAY_KEY
cd web
npx playwright test
