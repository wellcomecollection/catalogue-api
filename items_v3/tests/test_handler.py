"""The handler against the contract in spec/openapi.yaml."""

import importlib
import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from folio_inventory.locations import (
    CLOSED_STORES,
    CLOSED_STORES_LABEL,
    ResolvedLocation,
)
from folio_inventory.models import FolioEnrichedItem
from openapi_core import OpenAPI
from openapi_core.testing import MockRequest, MockResponse

import handler
from clients.catalogue_api import WorkGone, WorkNotFound
from models import LIBRARY, Availability, AvailabilitySlot, FolioItemState, Items

SPEC_PATH = Path(__file__).resolve().parent.parent / "spec" / "openapi.yaml"
SERVER = "https://api.wellcomecollection.org"

ITEMS = "/v3/works/{workId}/items"
MANIFEST = "/management/items-v3/manifest"

WORK_ID = "a2222222"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
# As the catalogue API returned it from folio-testing on 2026-12-04.
WORK = json.loads((FIXTURES / "work_a2239muq.json").read_text())
# The FOLIO item behind v9m3ewes, the work's first item.
FOLIO_ITEM_ID = next(
    i["value"]
    for i in WORK["items"][0]["identifiers"]
    if i["identifierType"]["id"] == "folio-item"
)
SHA = "0123456789abcdef0123456789abcdef01234567"


def invoke(
    resource: str, work_id: str | None = None, query: dict[str, str] | None = None
) -> dict[str, Any]:
    """Call the handler with a proxy event."""
    event = {
        "resource": resource,
        "httpMethod": "GET",
        "pathParameters": {"workId": work_id} if work_id is not None else None,
        # The gateway sends null, not {}, when there is no query string.
        "queryStringParameters": query,
    }
    return handler.handler(event)


@pytest.fixture(scope="session")
def openapi() -> OpenAPI:
    return OpenAPI.from_file_path(str(SPEC_PATH))


def assert_contract(openapi: OpenAPI, result: dict[str, Any], path: str) -> None:
    """The response is one the spec allows for a GET of this path."""
    openapi.validate_response(
        MockRequest(host_url=SERVER, method="get", path=f"/catalogue{path}"),
        MockResponse(
            data=result["body"].encode(),
            status_code=result["statusCode"],
            content_type=result["headers"]["Content-Type"],
            headers=result["headers"],
        ),
    )


def items_path(work_id: str) -> str:
    return ITEMS.replace("{workId}", work_id)


def library_slots() -> list[AvailabilitySlot]:
    # From today, since the handler reads the clock.
    today = datetime.now(UTC).date()
    days = (today + timedelta(days=i) for i in range(30))
    return [AvailabilitySlot(f"{d}T10:00:00.000Z", f"{d}T18:00:00.000Z") for d in days]


def requestable_state() -> FolioItemState:
    item = FolioEnrichedItem.model_validate(
        {
            "id": FOLIO_ITEM_ID,
            "status": "Available",
            "statisticalCodes": [{"code": "ONLINE REQUEST"}],
            "permanentLoanType": "Can circulate",
            "location": {"location": {"code": "sgser", "libraryName": "Closed stores"}},
        }
    )
    location = ResolvedLocation(CLOSED_STORES, CLOSED_STORES_LABEL)
    return FolioItemState(item, location, held=False)


def fetch_returning(
    result: Availability | Exception,
) -> Callable[..., Availability]:
    def fetch(work_id: str, *clients: Any) -> Availability:
        if isinstance(result, Exception):
            raise result
        return result

    return fetch


@pytest.fixture
def no_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    # The fetch is faked, so the clients are never used; don't build them from env.
    for name in ("catalogue_api_client", "folio_client", "content_api_client"):
        monkeypatch.setattr(handler.runtime, name, lambda *args: None)


@pytest.mark.usefixtures("no_clients")
def test_a_work_s_items_are_served_in_the_spec_s_shape(
    openapi: OpenAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    availability = Availability(
        items=Items(WORK["items"], {FOLIO_ITEM_ID: requestable_state()}),
        opening_times={LIBRARY: library_slots()},
    )
    monkeypatch.setattr(handler, "fetch_availability", fetch_returning(availability))

    result = invoke(ITEMS, WORK["id"])

    assert result["statusCode"] == 200
    assert result["headers"]["Cache-Control"] == "public, max-age=10"
    body = json.loads(result["body"])
    assert body["type"] == "ItemsList"
    assert body["totalResults"] == len(WORK["items"]) == 3
    assert [i.get("id") for i in body["results"]] == ["v9m3ewes", "kjvkk3vx", None]
    assert body["results"][0]["availableDates"]
    assert_contract(openapi, result, items_path(WORK["id"]))


@pytest.mark.usefixtures("no_clients")
def test_without_folio_the_items_are_as_indexed_and_not_cached(
    openapi: OpenAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    availability = Availability(
        items=Items(WORK["items"], folio_states=None),
        opening_times={LIBRARY: library_slots()},
    )
    monkeypatch.setattr(handler, "fetch_availability", fetch_returning(availability))

    result = invoke(ITEMS, WORK["id"])

    assert result["statusCode"] == 200
    assert result["headers"]["Cache-Control"] == "no-store"
    assert json.loads(result["body"])["results"] == WORK["items"]
    assert_contract(openapi, result, items_path(WORK["id"]))


@pytest.mark.usefixtures("no_clients")
def test_without_opening_times_no_item_has_dates_and_the_response_is_cached(
    openapi: OpenAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    availability = Availability(
        items=Items(WORK["items"], {FOLIO_ITEM_ID: requestable_state()}),
        opening_times=None,
    )
    monkeypatch.setattr(handler, "fetch_availability", fetch_returning(availability))

    result = invoke(ITEMS, WORK["id"])

    assert result["headers"]["Cache-Control"] == "public, max-age=10"
    results = json.loads(result["body"])["results"]
    assert not any("availableDates" in item for item in results)
    assert_contract(openapi, result, items_path(WORK["id"]))


@pytest.mark.usefixtures("no_clients")
@pytest.mark.parametrize(
    ("error", "status"),
    [(WorkNotFound(WORK_ID), 404), (WorkGone(WORK_ID), 410)],
    ids=["not-found", "gone"],
)
def test_a_work_that_is_not_visible_is_answered_as_v2_does(
    openapi: OpenAPI, monkeypatch: pytest.MonkeyPatch, error: Exception, status: int
) -> None:
    monkeypatch.setattr(handler, "fetch_availability", fetch_returning(error))

    result = invoke(ITEMS, WORK_ID)

    assert result["statusCode"] == status
    assert_contract(openapi, result, items_path(WORK_ID))


@pytest.mark.usefixtures("no_clients")
def test_a_failure_to_read_the_work_is_the_spec_s_500(
    openapi: OpenAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Including running out of time, which the fetch raises as TimeoutError.
    error = TimeoutError()
    monkeypatch.setattr(handler, "fetch_availability", fetch_returning(error))

    result = invoke(ITEMS, WORK_ID)

    assert result["statusCode"] == 500
    assert_contract(openapi, result, items_path(WORK_ID))


@pytest.mark.parametrize(
    ("query", "tenant"),
    [
        (None, "prod"),
        ({"folioTenant": "prod"}, "prod"),
        ({"folioTenant": "test"}, "test"),
        ({"folioTenant": "dev"}, "dev"),
    ],
    ids=["absent", "prod", "test", "dev"],
)
def test_folio_tenant_picks_the_folio_client(
    monkeypatch: pytest.MonkeyPatch, query: dict[str, str] | None, tenant: str
) -> None:
    monkeypatch.setattr(handler.runtime, "catalogue_api_client", lambda: None)
    monkeypatch.setattr(handler.runtime, "folio_client", lambda t: f"client for {t}")
    factories: list[Any] = []

    def fetch(
        work_id: str, catalogue: Any, folio_client: Any, *rest: Any
    ) -> Availability:
        factories.append(folio_client)
        return Availability(Items([], {}), opening_times=None)

    monkeypatch.setattr(handler, "fetch_availability", fetch)

    assert invoke(ITEMS, WORK_ID, query)["statusCode"] == 200
    assert factories[0]() == f"client for {tenant}"


@pytest.mark.parametrize("value", ["staging", "PROD", ""])
def test_an_unknown_folio_tenant_is_400(openapi: OpenAPI, value: str) -> None:
    result = invoke(ITEMS, WORK_ID, {"folioTenant": value})

    assert result["statusCode"] == 400
    assert json.loads(result["body"])["description"] == (
        f"folioTenant: '{value}' is not a valid value. "
        "Please choose one of: ['prod', 'test', 'dev']"
    )
    assert_contract(openapi, result, items_path(WORK_ID))


@pytest.mark.parametrize(
    "work_id", ["", "A2222222", "a222222", "a2222222x", "a222222l"]
)
def test_a_malformed_id_is_404(work_id: str) -> None:
    assert invoke(ITEMS, work_id)["statusCode"] == 404


def test_an_unrouted_resource_is_404() -> None:
    assert invoke("/v3/works/{workId}")["statusCode"] == 404


def test_manifest_matches_the_spec_and_is_never_cached(openapi: OpenAPI) -> None:
    result = invoke(MANIFEST)

    assert result["statusCode"] == 200
    assert result["headers"]["Cache-Control"] == "no-store"
    assert json.loads(result["body"])["commit"] == "unknown"
    assert_contract(openapi, result, MANIFEST)


@pytest.fixture
def with_commit(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The handler as CI builds it. BUILD_COMMIT is read once, at import."""
    monkeypatch.setenv("BUILD_COMMIT", SHA)
    yield importlib.reload(handler)
    monkeypatch.undo()
    importlib.reload(handler)


def test_manifest_reports_the_commit_baked_into_the_image(with_commit: Any) -> None:
    body = json.loads(with_commit.handler({"resource": MANIFEST})["body"])

    assert body == {"commit": SHA, "startedAt": with_commit.STARTED_AT}
