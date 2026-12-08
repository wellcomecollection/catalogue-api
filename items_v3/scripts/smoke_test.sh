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
headers=$(mktemp)
trap 'rm -f "$body" "$headers"' EXIT

# Sets $status, 000 when the request itself failed, and leaves the body in $body
# and the headers in $headers.
get() {
  status=$(curl -sS -m 10 -D "$headers" -o "$body" -w '%{http_code}' "$@" || true)
}

header() {
  grep -i "^$1:" "$headers" | head -n 1 | cut -d: -f2- | tr -d '[:space:]' || true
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

# A degraded response passes too: it has the same shape, and an upstream being
# down is not the deploy's fault. It is reported as a warning instead.
serves_known_work() {
  get -H "x-api-key: $ITEMS_API_KEY" "$known_work_url"
  description=$(field .description)
  [ "$status" = 200 ] && jq -e '
    .type == "ItemsList"
    and (.results | length) > 0
    and .totalResults == (.results | length)
    and all(.results[]; .type == "Item")
  ' "$body" >/dev/null 2>&1
}

# Only the handler checks folioTenant, so its 400 shows the query string
# reaches the Lambda.
rejects_unknown_tenant() {
  get -H "x-api-key: $ITEMS_API_KEY" "$known_work_url?folioTenant=not-a-tenant"
  description=$(field .description)
  [ "$status" = 400 ] && [[ "$description" == "folioTenant:"* ]]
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

retry rejects_unknown_tenant ||
  fail "items route with an unknown folioTenant answered $status '$description', expected the handler's 400"
echo "items route passes its query string to the handler"

retry serves_known_work ||
  fail "items route for a known work answered $status '$description', expected an ItemsList with its items"
items=$(field .totalResults)
if [ "$(header cache-control)" = "no-store" ]; then
  echo "::warning::items route served a known work's $items items degraded; see the Lambda's logs for the upstream that failed"
else
  echo "items route serves a known work's $items items"
fi
