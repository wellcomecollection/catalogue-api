"""Per-request registry selection with the idDatabase query parameter."""

import inspect
from collections.abc import Iterator
from functools import partial
from typing import Any

import pytest
import structlog
from conftest import AssertContract, Invoke, body
from structlog.typing import EventDict

from adapters import handler
from core.models import SourceRow
from core.repository import Repository

FORWARD = "/identifiers/v1/{canonicalId}"
REVERSE = "/identifiers/v1/by-source/{sourceSystem}/{value}"
SOURCE_SYSTEMS = "/identifiers/v1/source-systems"

# Item ka345678 in the alternate registry, carrying a different FOLIO UUID from
# the default seed so a response shows which registry answered.
ALT_ROWS = [
    SourceRow("Item", "sierra-item-number", "i17777", "2020-01-01T00:00:00Z"),
    SourceRow(
        "Item",
        "folio-item",
        "00000000-0000-4000-8000-000000000001",
        "2026-11-10T09:00:00Z",
    ),
]


class AltRepository:
    def get_by_canonical(self, canonical_id: str) -> list[SourceRow]:
        return list(ALT_ROWS) if canonical_id == "ka345678" else []

    def get_by_source(
        self, ontology_type: str, source_system: str, source_id: str
    ) -> str | None:
        for row in ALT_ROWS:
            if (row.ontology_type, row.source_system, row.source_id) == (
                ontology_type,
                source_system,
                source_id,
            ):
                return "ka345678"
        return None


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Register a `folio` alias backed by AltRepository; record each build."""
    built: list[str] = []

    def build() -> Repository:
        built.append("folio")
        return AltRepository()

    monkeypatch.setattr(handler, "_extra_factories", {"folio": build})
    monkeypatch.setattr(handler, "_extra_services", {})
    return built


def folio_uuids(result: dict) -> list[str]:
    return [
        r["value"]
        for r in body(result)["sourceIdentifiers"]
        if r["sourceSystem"] == "folio-item"
    ]


@pytest.mark.usefixtures("builds")
def test_default_reads_the_default_registry(
    invoke: Invoke, assert_contract: AssertContract
) -> None:
    result = invoke(FORWARD, {"canonicalId": "ka345678"})
    assert_contract(result, "GET", FORWARD, 200)
    assert folio_uuids(result) == ["3f2a...uuid"]


@pytest.mark.usefixtures("builds")
def test_forward_with_a_known_alias_reads_that_registry(
    invoke: Invoke, assert_contract: AssertContract
) -> None:
    query = {"idDatabase": "folio"}
    result = invoke(FORWARD, {"canonicalId": "ka345678"}, query=query)
    assert_contract(result, "GET", FORWARD, 200, query=query)
    assert folio_uuids(result) == ["00000000-0000-4000-8000-000000000001"]


@pytest.mark.usefixtures("builds")
def test_reverse_with_a_known_alias_reads_that_registry(
    invoke: Invoke, assert_contract: AssertContract
) -> None:
    path = {
        "sourceSystem": "folio-item",
        "value": "00000000-0000-4000-8000-000000000001",
    }
    query = {"type": "Item", "idDatabase": "folio"}
    result = invoke(REVERSE, path, query=query)
    assert_contract(result, "GET", REVERSE, 200, query=query)
    assert body(result) == {"canonicalId": "ka345678"}

    # The same UUID is not in the default registry.
    assert invoke(REVERSE, path, query={"type": "Item"})["statusCode"] == 404


@pytest.mark.usefixtures("builds")
@pytest.mark.parametrize("alias", ["staging", "FOLIO"])
def test_unknown_alias_is_400(
    alias: str, invoke: Invoke, assert_contract: AssertContract
) -> None:
    query = {"idDatabase": alias}
    result = invoke(FORWARD, {"canonicalId": "ka345678"}, query=query)
    assert_contract(result, "GET", FORWARD, 400, query=query)
    assert body(result)["error"] == "badRequest"


@pytest.mark.usefixtures("builds")
def test_empty_alias_reads_the_default_registry(
    invoke: Invoke, assert_contract: AssertContract
) -> None:
    query = {"idDatabase": ""}
    result = invoke(FORWARD, {"canonicalId": "ka345678"}, query=query)
    assert_contract(result, "GET", FORWARD, 200, query=query)
    assert result == invoke(FORWARD, {"canonicalId": "ka345678"})


@pytest.mark.usefixtures("builds")
def test_alias_etag_never_matches_the_default_etag(invoke: Invoke) -> None:
    path = {"canonicalId": "ka345678"}
    default = invoke(FORWARD, path)
    aliased = invoke(FORWARD, path, query={"idDatabase": "folio"})
    assert aliased["headers"]["ETag"] == 'W/"folio:2-2026-11-10T09:00:00Z"'

    revalidated = invoke(
        FORWARD,
        path,
        query={"idDatabase": "folio"},
        headers={"If-None-Match": default["headers"]["ETag"]},
    )
    assert revalidated["statusCode"] == 200

    unchanged = invoke(
        FORWARD,
        path,
        query={"idDatabase": "folio"},
        headers={"If-None-Match": aliased["headers"]["ETag"]},
    )
    assert unchanged["statusCode"] == 304


def test_alias_repository_is_built_once_on_first_use(
    invoke: Invoke, builds: list[str]
) -> None:
    assert builds == []
    for _ in range(2):
        invoke(FORWARD, {"canonicalId": "ka345678"}, query={"idDatabase": "folio"})
    assert builds == ["folio"]


@pytest.mark.usefixtures("builds")
def test_source_systems_ignores_the_alias(invoke: Invoke) -> None:
    default = invoke(SOURCE_SYSTEMS)
    aliased = invoke(SOURCE_SYSTEMS, query={"idDatabase": "staging"})
    assert aliased["statusCode"] == 200
    assert aliased["headers"]["ETag"] == default["headers"]["ETag"]


def test_rds_aliases_come_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def build(**settings: Any) -> AltRepository:
        calls.append(settings)
        return AltRepository()

    monkeypatch.setattr(handler, "BACKEND", "rds")
    monkeypatch.setattr(handler.RdsDataRepository, "build", build)
    monkeypatch.setenv(
        "IDENTIFIERS_EXTRA_DATABASES",
        '{"folio": {"resource_arn": "cluster", "secret_arn": "secret",'
        ' "assume_role_arn": "role"}}',
    )

    factories = handler._extra_repo_factories()
    assert factories is not None
    assert list(factories) == ["folio"]
    assert calls == []
    factories["folio"]()
    assert calls == [
        {"resource_arn": "cluster", "secret_arn": "secret", "assume_role_arn": "role"}
    ]


def test_configured_keys_match_the_build_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The keys lambda.tf writes; a renamed build() parameter must fail here.
    monkeypatch.setattr(handler, "BACKEND", "rds")
    monkeypatch.setenv(
        "IDENTIFIERS_EXTRA_DATABASES",
        '{"folio": {"resource_arn": "cluster", "secret_arn": "secret",'
        ' "assume_role_arn": "role"}}',
    )
    factories = handler._extra_repo_factories()
    assert factories is not None
    factory = factories["folio"]
    assert isinstance(factory, partial)
    inspect.signature(handler.RdsDataRepository.build).bind(**factory.keywords)


@pytest.mark.parametrize("raw", ["not json", '["folio"]', '{"folio": "cluster"}'])
def test_malformed_alias_config_is_reported_as_none(
    raw: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IDENTIFIERS_EXTRA_DATABASES", raw)
    assert handler._extra_repo_factories() is None


def test_malformed_alias_config_fails_aliased_requests_as_ours(
    invoke: Invoke, assert_contract: AssertContract, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(handler, "_extra_factories", None)
    monkeypatch.setattr(handler, "_extra_services", {})
    query = {"idDatabase": "folio"}
    aliased = invoke(FORWARD, {"canonicalId": "ka345678"}, query=query)
    assert_contract(aliased, "GET", FORWARD, 500, query=query)
    assert body(aliased)["error"] == "internalServerError"

    # The default registry keeps serving.
    assert invoke(FORWARD, {"canonicalId": "ka345678"})["statusCode"] == 200


@pytest.mark.usefixtures("builds")
def test_aliased_bare_reverse_gets_the_short_ttl(invoke: Invoke) -> None:
    path = {"sourceSystem": "sierra-item-number", "value": "i17777"}
    default = invoke(REVERSE, path, query={"type": "Item"})
    aliased = invoke(REVERSE, path, query={"type": "Item", "idDatabase": "folio"})
    assert default["headers"]["Cache-Control"] == "public, max-age=86400"
    assert aliased["headers"]["Cache-Control"] == "public, max-age=300"
    assert "ETag" not in aliased["headers"]


@pytest.fixture
def logs() -> Iterator[list[EventDict]]:
    with structlog.testing.capture_logs(
        processors=[structlog.contextvars.merge_contextvars]
    ) as entries:
        yield entries


@pytest.mark.usefixtures("builds")
@pytest.mark.parametrize(
    ("sent", "logged"), [("folio", "folio"), ("an-api-key", "unknown")]
)
def test_only_configured_aliases_are_logged(
    sent: str, logged: str, invoke: Invoke, logs: list[EventDict]
) -> None:
    invoke(FORWARD, {"canonicalId": "ka345678"}, query={"idDatabase": sent})
    completed = [e for e in logs if e["event"] == "Request completed"]
    assert [e["query_id_database"] for e in completed] == [logged]
