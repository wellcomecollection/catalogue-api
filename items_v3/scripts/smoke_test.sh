#!/usr/bin/env bash
# Checks a deployed items v3 service answers through its public host.
# Usage: ITEMS_API_KEY=... smoke_test.sh BASE_URL COMMIT
set -euo pipefail

base_url=${1:?base URL, e.g. https://api-stage.wellcomecollection.org/catalogue}
commit=${2:?the commit that was deployed}
: "${ITEMS_API_KEY:?}"

# Seconds between manifest attempts. The function has updated by now, so this
# only rides out a slow first start.
retry_wait=${SMOKE_RETRY_WAIT:-5}

# Not a work id, so the handler answers 404 whatever the service reads.
items_url="$base_url/v3/works/not-a-work-id/items"

fail() {
  echo "::error::$*"
  exit 1
}

running=""
for _ in $(seq 1 12); do
  running=$(curl -sS -m 10 "$base_url/management/items-v3/manifest" | jq -r '.commit // empty' 2>/dev/null || true)
  [ "$running" = "$commit" ] && break
  sleep "$retry_wait"
done
[ "$running" = "$commit" ] || fail "manifest reports commit '$running', expected '$commit'"
echo "manifest reports $running"

# 404 here means the gateway has lost the route. Anything else but 403 means
# it has stopped asking for a key.
status=$(curl -sS -m 10 -o /dev/null -w '%{http_code}' "$items_url")
[ "$status" = 403 ] || fail "items route without a key answered $status, expected 403"
echo "items route refuses a request without a key"

body=$(mktemp)
status=$(curl -sS -m 10 -o "$body" -w '%{http_code}' -H "x-api-key: $ITEMS_API_KEY" "$items_url")
description=$(jq -r '.description // empty' "$body" 2>/dev/null || true)
rm -f "$body"
# The gateway's own 404 says "Page not found", so the description shows the
# Lambda answered.
[ "$status" = 404 ] && [[ "$description" == "Work not found"* ]] ||
  fail "items route with the key answered $status '$description', expected the handler's 404"
echo "items route reaches the handler with the key"
