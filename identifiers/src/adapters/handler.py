"""API Gateway Lambda-proxy handler: HTTP <-> core.

A pure function from a proxy event to a proxy response dict, matching the
folio-api prototype's idiom. It performs no business logic itself — it routes by
``resource``, calls the service, maps domain errors to status codes, and applies
the conditional-GET (ETag / If-None-Match -> 304) behaviour.

Error bodies follow this API's own contract (`{error, message}`), which differs
from folio-api's `{message}` shape — see the README.
"""

import json
import os
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from typing import Any
from urllib.parse import unquote

import structlog

from adapters.logger import setup_logging
from adapters.rds_data_repo import RdsDataRepository
from adapters.sqlite_repo import SqliteRepository, build_seeded_connection
from core.repository import Repository
from core.service import (
    FORWARD_MAX_AGE,
    BadRequest,
    IdentifiersService,
    LookupResult,
    NotFound,
)

setup_logging()
logger = structlog.get_logger(__name__)

# Backend selection (prototype default: the seeded SQLite store). Set
# IDENTIFIERS_BACKEND=rds to read the real Aurora ID Registry over the RDS Data
# API instead — see adapters/rds_data_repo.py and the README. Either backend
# satisfies the same Repository protocol; nothing in `core` changes.
BACKEND = os.environ.get("IDENTIFIERS_BACKEND", "sqlite").lower()


def _build_repo() -> Repository:
    if BACKEND == "rds":
        return RdsDataRepository.build_from_env()
    return SqliteRepository(build_seeded_connection())


# Built once per warm container (here, per process), mirroring how a Lambda
# binds a module-level client.
_repo = _build_repo()
_service = IdentifiersService(_repo)

# Registries other than the default, selected per request with idDatabase
# (wellcomecollection/platform#6658). JSON object of alias -> RDS settings.
ID_DATABASE_PARAM = "idDatabase"


def _extra_repo_factories() -> dict[str, Callable[[], Repository]] | None:
    """None when the config is malformed, so aliased requests fail as ours, not theirs."""
    try:
        config: dict[str, dict[str, str]] = json.loads(
            os.environ.get("IDENTIFIERS_EXTRA_DATABASES") or "{}"
        )
        if not all(isinstance(settings, dict) for settings in config.values()):
            raise ValueError("every alias must map to an object")
    except (ValueError, AttributeError):
        # Bad alias config must not take the default registry down with it.
        logger.exception("Malformed IDENTIFIERS_EXTRA_DATABASES")
        return None
    if BACKEND != "rds":
        # Locally every alias reads the seeded store.
        return {alias: _build_repo for alias in config}
    return {
        alias: partial(RdsDataRepository.build, **settings)
        for alias, settings in config.items()
    }


_extra_factories = _extra_repo_factories()
# Built on first use, so a broken alias cannot stop the default path starting.
_extra_services: dict[str, IdentifiersService] = {}

_FORWARD = "/identifiers/v1/{canonicalId}"
_REVERSE = "/identifiers/v1/by-source/{sourceSystem}/{value}"
_SOURCE_SYSTEMS = "/identifiers/v1/source-systems"
_MANIFEST = "/management/manifest"

# Baked into the image by CI, since a running container has no repository to ask.
# The Dockerfile always defines it, so an image built without the build argument
# carries it empty rather than absent. "unknown" matches ManifestRoute.scala and
# the concepts controller, so the same string means the same thing everywhere.
BUILD_COMMIT = os.environ.get("BUILD_COMMIT") or "unknown"
# Module import is close enough to process start, and it is what a warm
# container reports for its whole life, which is the useful reading.
STARTED_AT = datetime.now(UTC).isoformat().replace("+00:00", "Z")


def handler(event: dict, context: Any = None) -> dict:
    request_context = event.get("requestContext") or {}
    identity = request_context.get("identity") or {}
    query = event.get("queryStringParameters") or {}
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        gateway_request_id=request_context.get("requestId"),
        api_key_id=identity.get("apiKeyId"),
        resource=event.get("resource"),
        path=event.get("path"),
        path_parameters=_decode_path_params(event.get("pathParameters")),
        # Named rather than the whole query, so a client's arbitrary parameter
        # names (or an API key sent there by mistake) never reach the logs.
        query_type=query.get("type"),
        query_include=query.get("include"),
        query_id_database=_loggable_alias(query.get(ID_DATABASE_PARAM) or None),
    )
    start_time = time.perf_counter()
    response = _route(event)
    end_time = time.perf_counter()
    logger.info(
        "Request completed",
        status=response.get("statusCode"),
        duration_ms=round((end_time - start_time) * 1000, 2),
    )
    return response


def _route(event: dict) -> dict:
    resource = event.get("resource")
    path_params = _decode_path_params(event.get("pathParameters"))
    query = event.get("queryStringParameters") or {}
    # An empty value reads the default, so consumers can leave it blank in config.
    id_database = query.get(ID_DATABASE_PARAM) or None

    if resource == _MANIFEST:
        # Ahead of the try: it reads two module constants and can raise nothing
        # the error mapping below would have anything useful to say about. It
        # does still depend on the repository built at import, so a Lambda that
        # fails to initialise serves no manifest either.
        return _manifest()

    try:
        if resource == _SOURCE_SYSTEMS:
            result = _service.list_source_systems()
        elif resource == _FORWARD:
            result = _service_for(id_database).resolve_canonical(
                path_params.get("canonicalId", "")
            )
        elif resource == _REVERSE:
            result = _service_for(id_database).resolve_source(
                source_system=path_params.get("sourceSystem", ""),
                value=path_params.get("value", ""),
                type_=query.get("type"),
                include=query.get("include"),
            )
        else:
            return _error(404, "notFound", "no mapping found")
    except BadRequest as exc:
        return _error(400, exc.code, exc.message)
    except NotFound as exc:
        return _error(404, exc.code, exc.message)
    except Exception as exc:
        logger.exception("Lookup failed", error=str(exc))
        return _error(500, "internalServerError", "the request could not be completed")

    # The source-system list is the same for every registry, so it ignores idDatabase.
    if resource != _SOURCE_SYSTEMS and id_database is not None:
        result = _scoped(result, id_database)
    return _ok(event, result)


def _service_for(id_database: str | None) -> IdentifiersService:
    if id_database is None:
        return _service
    if _extra_factories is None:
        # A 500, so a broken deployment trips the alarm rather than blaming the caller.
        raise RuntimeError("IDENTIFIERS_EXTRA_DATABASES is malformed")
    if id_database not in _extra_factories:
        raise BadRequest("badRequest", "idDatabase is not a known database alias")
    if id_database not in _extra_services:
        _extra_services[id_database] = IdentifiersService(
            _extra_factories[id_database]()
        )
    return _extra_services[id_database]


def _scoped(result: LookupResult, id_database: str) -> LookupResult:
    """Alias-scope the ETag and cap the TTL, since an aliased registry can be respun."""
    etag = result.etag
    if etag is not None:
        weak = "W/" if etag.startswith("W/") else ""
        opaque = etag.removeprefix("W/").strip('"')
        etag = f'{weak}"{id_database}:{opaque}"'
    return replace(
        result, etag=etag, cache_control=f"public, max-age={FORWARD_MAX_AGE}"
    )


def _loggable_alias(id_database: str | None) -> str | None:
    """Only configured aliases are logged, so a mistaken secret never is."""
    if id_database is None or id_database in (_extra_factories or {}):
        return id_database
    return "unknown"


def _decode_path_params(raw: dict | None) -> dict[str, str]:
    """Percent-decode each path parameter.

    A REST API gateway passes path parameters through as they arrived on the
    wire, so an identifier containing `/` or `%` reaches us as `%2F` or `%25`.
    """
    return {key: unquote(value) for key, value in (raw or {}).items()}


def _ok(event: dict, result: LookupResult) -> dict:
    headers = {"Cache-Control": result.cache_control}
    if result.etag is not None:
        headers["ETag"] = result.etag
        if _if_none_match(event, result.etag):
            # Conditional GET: unchanged since the supplied ETag.
            return {"statusCode": 304, "headers": headers, "body": ""}

    headers["Content-Type"] = "application/json"
    return {
        "statusCode": 200,
        "headers": headers,
        "body": json.dumps(result.body.to_dict()),
    }


def _if_none_match(event: dict, etag: str) -> bool:
    """True if the client's If-None-Match lists our ETag.

    Prototype simplification: exact token match (the client echoes the ETag we
    issued). A production gateway would apply full weak-comparison semantics.
    """
    header = _header(event, "If-None-Match")
    if not header:
        return False
    return etag in [token.strip() for token in header.split(",")]


def _header(event: dict, name: str) -> str | None:
    """Case-insensitive lookup over proxy-event headers."""
    headers: dict[str, str] = event.get("headers") or {}
    lowered = name.lower()
    for key, value in headers.items():
        if key.lower() == lowered:
            return value
    return None


def _manifest() -> dict:
    """The commit this image is running, for Backplane.

    No-store because a cached response would report the previous deployment.
    """
    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": json.dumps({"commit": BUILD_COMMIT, "startedAt": STARTED_AT}),
    }


def _error(status_code: int, code: str, message: str) -> dict:
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps({"error": code, "message": message}),
    }
