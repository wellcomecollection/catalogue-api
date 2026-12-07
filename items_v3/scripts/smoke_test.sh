#!/usr/bin/env bash
# Checks a deployed items v3 service answers through its public host.
# Usage: ITEMS_API_KEY=... smoke_test.sh BASE_URL COMMIT
set -euo pipefail

base_url=${1:?base URL, e.g. https://api-stage.wellcomecollection.org/catalogue}
commit=${2:?the full commit SHA that was deployed}
: "${ITEMS_API_KEY:?}"

# Seconds between attempts. The function has updated by now, so this only
# rides out a slow first start or a dropped request.
retry_wait=${SMOKE_RETRY_WAIT:-5}

# Not a work id, so the handler answers 404 whatever the service reads.
items_url="$base_url/v3/works/not-a-work-id/items"

# A work with items in the index, as the README's example.
known_work_url="$base_url/v3/works/a2239muq/items"

body=$(mktemp)
trap 'rm -f "$body"' EXIT

# Sets $status, 000 when the request itself failed, and leaves the body in $body.
get() {
  status=$(curl -sS -m 10 -o "$body" -w '%{http_code}' "$@" || true)
}

field() {
  jq -r "$1 // empty" "$body" 2>/dev/null || true
}

retry() {
  for _ in $(seq 1 12); do
    "$@" && return 0
    sleep "$retry_wait"
  done
  return 1
}

fail() {
  echo "::error::$*"
  exit 1
}

manifest_reports_commit() {
  get "$base_url/management/items-v3/manifest"
  running=$(field .commit)
  [ "$running" = "$commit" ]
}

# The label is the gateway's, so a 403 from anywhere else on the path fails.
refuses_without_key() {
  get "$items_url"
  label=$(field .label)
  [ "$status" = 403 ] && [ "$label" = "Invalid API key" ]
}

# The gateway's own 404 says "Page not found", so the description shows the
# Lambda answered.
reaches_handler_with_key() {
  get -H "x-api-key: $ITEMS_API_KEY" "$items_url"
  description=$(field .description)
  [ "$status" = 404 ] && [[ "$description" == "Work not found"* ]]
}

# A placeholder until the Lambda has its catalogue API settings: without them the
# handler answers a known work with its own 500. It fails on the first deploy
# that serves items, degraded or not (FOLIO's settings are platform#6962), so
# that this is replaced with a check of the items' shape.
answers_without_upstreams() {
  get -H "x-api-key: $ITEMS_API_KEY" "$known_work_url"
  description=$(field .description)
  [ "$status" = 500 ] && [ "$description" = "Internal Server Error" ]
}

retry manifest_reports_commit ||
  fail "manifest answered $status with commit '$running', expected '$commit'"
echo "manifest reports $running"

# A 404 here means the gateway has lost the route. Anything else but the
# gateway's 403 means it has stopped asking for a key.
retry refuses_without_key ||
  fail "items route without a key answered $status '$label', expected the gateway's 403"
echo "items route refuses a request without a key"

retry reaches_handler_with_key ||
  fail "items route with the key answered $status '$description', expected the handler's 404"
echo "items route reaches the handler with the key"

retry answers_without_upstreams ||
  fail "items route for a known work answered $status '$description', not the handler's 500. If the handler serves items now, replace this check with one of the response's shape"
echo "items route answers a known work with the handler's 500, as it does until it has its upstreams"
