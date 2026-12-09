"""API Gateway Lambda-proxy handler for the items v3 service, routing the two paths
in spec/openapi.yaml."""

import json
import os
import re
import time
from datetime import UTC, datetime
from typing import Any

import structlog

import runtime
from clients.catalogue_api import WorkGone, WorkNotFound
from items import fetch_availability
from logger import setup_logging
from request_budget import Deadline
from update import updated_items

setup_logging()
logger = structlog.get_logger(__name__)

# The gateway resources, under the stage's /catalogue base path.
_ITEMS = "/v3/works/{workId}/items"
_MANIFEST = "/management/items-v3/manifest"

# A canonical id.
_WORK_ID = re.compile(r"[a-hjkmnp-z][a-hjkmnp-z2-9]{7}")

# A full response; the edge clamps longer TTLs to this anyway (README, Caching).
CACHE_CONTROL = "public, max-age=10"
# Without FOLIO the access conditions may be stale, so not even the edge keeps them.
DEGRADED_CACHE_CONTROL = "no-store"

# Baked into the image by CI. "unknown" matches the other services' manifests.
BUILD_COMMIT = os.environ.get("BUILD_COMMIT") or "unknown"
STARTED_AT = datetime.now(UTC).isoformat().replace("+00:00", "Z")


def handler(event: dict, context: Any = None) -> dict:
    request_context = event.get("requestContext") or {}
    work_id = (event.get("pathParameters") or {}).get("workId")
    query = event.get("queryStringParameters") or {}
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        gateway_request_id=request_context.get("requestId"),
        resource=event.get("resource"),
        work_id=work_id,
    )
    start_time = time.perf_counter()
    try:
        response = _route(event.get("resource"), work_id, query)
    except Exception:
        # The spec's 500, not the gateway's 502 for a Lambda that raised.
        logger.exception("Request failed")
        response = _error(500, "Internal Server Error", "Internal Server Error")
    logger.info(
        "Request completed",
        status=response.get("statusCode"),
        duration_ms=round((time.perf_counter() - start_time) * 1000, 2),
    )
    return response


def _route(resource: str | None, work_id: str | None, query: dict[str, str]) -> dict:
    if resource == _MANIFEST:
        return _manifest()
    if resource != _ITEMS:
        return _error(404, "Not Found", "Page not found")
    return _items(work_id or "", query.get("folioTenant", runtime.DEFAULT_FOLIO_TENANT))


def _items(work_id: str, folio_tenant: str) -> dict:
    if folio_tenant not in runtime.FOLIO_TENANTS:
        # Not prod: a mistyped tenant shouldn't quietly read production.
        allowed = ", ".join(f"'{tenant}'" for tenant in runtime.FOLIO_TENANTS)
        return _error(
            400,
            "Bad Request",
            f"folioTenant: '{folio_tenant}' is not a valid value. Please choose one of: [{allowed}]",
        )
    structlog.contextvars.bind_contextvars(folio_tenant=folio_tenant)
    if not _WORK_ID.fullmatch(work_id):
        return _not_found(work_id)
    deadline = Deadline(runtime.REQUEST_BUDGET_SECONDS)
    try:
        availability = fetch_availability(
            work_id,
            runtime.catalogue_api_client(),
            # Factories: a FOLIO or content API client that can't be built degrades.
            lambda: runtime.folio_client(folio_tenant),
            runtime.content_api_client,
            deadline,
        )
    except WorkNotFound:
        return _not_found(work_id)
    except WorkGone:
        return _error(410, "Gone", "This work has been deleted")
    items = updated_items(availability, datetime.now(UTC))
    degraded = availability.items.folio_states is None
    cache_control = DEGRADED_CACHE_CONTROL if degraded else CACHE_CONTROL
    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json", "Cache-Control": cache_control},
        "body": json.dumps(
            {"type": "ItemsList", "totalResults": len(items), "results": items}
        ),
    }


def _not_found(work_id: str) -> dict:
    return _error(404, "Not Found", f"Work not found for identifier {work_id}")


def _manifest() -> dict:
    """The commit this image is running. No-store, or a cache reports the last deploy."""
    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": json.dumps({"commit": BUILD_COMMIT, "startedAt": STARTED_AT}),
    }


def _error(status: int, label: str, description: str) -> dict:
    """The catalogue API's error shape, as v2 returns."""
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(
            {
                "errorType": "http",
                "httpStatus": status,
                "label": label,
                "description": description,
                "type": "Error",
            }
        ),
    }
