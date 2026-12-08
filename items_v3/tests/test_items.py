"""A work's items with their FOLIO state, through fake catalogue API and OKAPI servers."""

from typing import Any

import pytest
from conftest import TENANT, FakeCatalogueApi, FakeOkapi
from folio_inventory.locations import (
    CLOSED_STORES,
    CLOSED_STORES_LABEL,
    OPEN_SHELVES,
    ResolvedLocation,
)
from folio_inventory.models import FolioEnrichedItem

from clients.catalogue_api import CatalogueApiClient, WorkGone, WorkNotFound
from folio_client import FolioClient
from items import fetch_availability
from models import FolioItemState, Items, OpeningTimes
from request_budget import Deadline

WORK = "a2239muq"
CLUSTER = "folio-testing"
# A physical bib merged with its e-bib, so two FOLIO instances. The e-bib's
# instance is taken to hold no physical items.
INSTANCE_A = "f7947c76-afff-5622-8e71-92a76b656cf7"
INSTANCE_B = "3bbf5972-492e-5ac2-ae0e-eb5550941d4f"
HELD = "1c6a9c74-e12e-5c80-9e59-a5a5cff9d4c8"
SUPPRESSED = "4230b51b-66db-5ceb-b7cc-5c7742fd4040"
NEW_IN_FOLIO = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
HOLDINGS = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"

IAH = "/inventory-hierarchy/items-and-holdings"
REQUESTS = "/circulation/requests"


def identifier(identifier_type: str, value: str) -> dict[str, Any]:
    return {
        "identifierType": {"id": identifier_type, "type": "IdentifierType"},
        "value": value,
        "type": "Identifier",
    }


def physical_item(item_id: str, folio_id: str) -> dict[str, Any]:
    return {
        "id": item_id,
        "identifiers": [identifier("folio-item", folio_id)],
        "locations": [{"locationType": {"id": "closed-stores"}}],
        "type": "Item",
    }


DIGITAL_ITEM = {
    "identifiers": [],
    "locations": [{"locationType": {"id": "iiif-presentation"}}],
    "type": "Item",
}


def work_doc(identifiers: list[dict[str, Any]], items: list[dict[str, Any]]) -> dict:
    # As the catalogue API returns it with include=identifiers,items.
    return {"id": WORK, "identifiers": identifiers, "items": items, "type": "Work"}


MERGED_WORK = work_doc(
    [
        identifier("folio-instance", INSTANCE_A),
        identifier("sierra-system-number", "b15192982"),
        identifier("folio-instance", INSTANCE_B),
    ],
    [
        physical_item("v9m3ewes", HELD),
        physical_item("kjvkk3vx", SUPPRESSED),
        DIGITAL_ITEM,
    ],
)


def folio_item(item_id: str, *, suppressed: bool = False) -> dict[str, Any]:
    # Trimmed from a real items-and-holdings response.
    return {
        "id": item_id,
        "holdingsRecordId": HOLDINGS,
        "status": "Available",
        "suppressFromDiscovery": suppressed,
        "location": {
            "location": {
                "code": "sgser",
                "name": "Closed stores journals",
                "libraryName": "Closed stores",
            }
        },
    }


def record(instance_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    # An item must link to a holdings record in the same response to be accepted.
    holdings = [{"id": HOLDINGS}] if items else []
    return {"instanceId": instance_id, "holdings": holdings, "items": items}


def state(item: dict[str, Any], *, held: bool) -> FolioItemState:
    return FolioItemState(
        FolioEnrichedItem.model_validate(item),
        ResolvedLocation(CLOSED_STORES, CLOSED_STORES_LABEL),
        held=held,
    )


def ok(body: Any) -> Any:
    return lambda *_: (200, body, {})


class NoOpeningTimes:
    def opening_times(self) -> OpeningTimes:
        return {}


def work_items(
    work_id: str, catalogue: CatalogueApiClient, folio: FolioClient
) -> Items:
    """The availability path's items, with no content API to wait on."""
    availability = fetch_availability(
        work_id,
        catalogue,
        lambda: folio,
        NoOpeningTimes,  # type: ignore[arg-type]
        Deadline(5),
    )
    return availability.items


@pytest.fixture
def clients(
    catalogue_api: FakeCatalogueApi, okapi: FakeOkapi
) -> tuple[CatalogueApiClient, FolioClient]:
    return (
        CatalogueApiClient(catalogue_api.url, elastic_cluster=CLUSTER),
        FolioClient(okapi.url, TENANT, username="svc", password="secret"),
    )


def test_a_merged_work_with_physical_and_digital_items(
    catalogue_api: FakeCatalogueApi,
    okapi: FakeOkapi,
    clients: tuple[CatalogueApiClient, FolioClient],
) -> None:
    catalogue_api.works[WORK] = MERGED_WORK
    okapi.routes[IAH] = ok(
        [
            record(
                INSTANCE_A,
                [
                    folio_item(HELD),
                    folio_item(SUPPRESSED, suppressed=True),
                    folio_item(NEW_IN_FOLIO),
                ],
            ),
            record(INSTANCE_B, []),
        ]
    )
    okapi.routes[REQUESTS] = ok({"requests": [{"itemId": HELD}], "totalRecords": 1})

    result = work_items(WORK, *clients)

    assert result == Items(
        # Every indexed item, digital included, in catalogue order.
        catalogue_items=MERGED_WORK["items"],
        # Only the indexed FOLIO items: the one FOLIO gained since is left out.
        folio_states={
            HELD: state(folio_item(HELD), held=True),
            # A suppressed item isn't typed, as the pipeline leaves it out.
            SUPPRESSED: FolioItemState(
                FolioEnrichedItem.model_validate(
                    folio_item(SUPPRESSED, suppressed=True)
                ),
                None,
                held=False,
            ),
        },
    )
    [iah] = okapi.calls_to(IAH)
    assert iah.body["instanceIds"] == [INSTANCE_A, INSTANCE_B]
    # By instance, so the query's length doesn't grow with the work's items.
    [requests] = okapi.calls_to(REQUESTS)
    assert requests.query == (
        f'(instanceId==("{INSTANCE_A}" or "{INSTANCE_B}") and status==Open*)'
    )
    assert catalogue_api.requests == [
        (
            f"/works/{WORK}",
            {"include": ["identifiers,items"], "elasticCluster": [CLUSTER]},
        )
    ]


def test_a_work_with_no_folio_instance_calls_no_folio(
    catalogue_api: FakeCatalogueApi,
    okapi: FakeOkapi,
    clients: tuple[CatalogueApiClient, FolioClient],
) -> None:
    # A CALM work with only a digital item.
    catalogue_api.works[WORK] = work_doc(
        [identifier("calm-ref-no", "GC176/C/1")], [DIGITAL_ITEM]
    )

    assert work_items(WORK, *clients) == Items(
        catalogue_items=[DIGITAL_ITEM], folio_states={}
    )
    assert okapi.calls == []


def test_a_work_with_no_items(
    catalogue_api: FakeCatalogueApi,
    okapi: FakeOkapi,
    clients: tuple[CatalogueApiClient, FolioClient],
) -> None:
    catalogue_api.works[WORK] = work_doc([identifier("folio-instance", INSTANCE_A)], [])

    assert work_items(WORK, *clients) == Items(catalogue_items=[], folio_states={})
    # No catalogue item for FOLIO to update.
    assert okapi.calls == []


def test_an_unknown_work_is_not_found_and_calls_no_folio(
    okapi: FakeOkapi, clients: tuple[CatalogueApiClient, FolioClient]
) -> None:
    with pytest.raises(WorkNotFound):
        work_items(WORK, *clients)
    assert okapi.calls == []


@pytest.mark.parametrize("status", [302, 410])
def test_a_merged_or_deleted_work_is_gone_and_calls_no_folio(
    status: int,
    catalogue_api: FakeCatalogueApi,
    okapi: FakeOkapi,
    clients: tuple[CatalogueApiClient, FolioClient],
) -> None:
    # A 302 is a merged work: its redirect is not followed.
    catalogue_api.statuses[WORK] = status

    with pytest.raises(WorkGone):
        work_items(WORK, *clients)
    assert [path for path, _ in catalogue_api.requests] == [f"/works/{WORK}"]
    assert okapi.calls == []


def test_without_a_cluster_the_catalogue_api_uses_its_default(
    catalogue_api: FakeCatalogueApi,
) -> None:
    catalogue_api.works[WORK] = MERGED_WORK

    CatalogueApiClient(catalogue_api.url).visible_work(WORK)

    assert catalogue_api.requests == [
        (f"/works/{WORK}", {"include": ["identifiers,items"]})
    ]


def test_a_rejected_record_leaves_its_items_as_indexed(
    catalogue_api: FakeCatalogueApi,
    okapi: FakeOkapi,
    clients: tuple[CatalogueApiClient, FolioClient],
) -> None:
    # An item that links to no holdings record, which the pipeline rejects too.
    orphan = {**folio_item(HELD), "holdingsRecordId": "not-in-the-response"}
    catalogue_api.works[WORK] = MERGED_WORK
    okapi.routes[IAH] = ok(
        [{"instanceId": INSTANCE_A, "holdings": [], "items": [orphan]}]
    )
    okapi.routes[REQUESTS] = ok({"requests": [], "totalRecords": 0})

    assert work_items(WORK, *clients).folio_states == {}


def test_a_bound_with_item_takes_its_hosts_location(
    catalogue_api: FakeCatalogueApi,
    okapi: FakeOkapi,
    clients: tuple[CatalogueApiClient, FolioClient],
) -> None:
    host = {
        **folio_item(HELD),
        "location": {
            "location": {
                "code": "wgmem",
                "name": "Medical collection",
                "libraryName": "Open shelves",
            }
        },
    }
    bound = {
        **folio_item(SUPPRESSED),
        "location": {"location": {"code": "bwith", "libraryName": "Closed stores"}},
    }
    catalogue_api.works[WORK] = MERGED_WORK
    okapi.routes[IAH] = ok(record(INSTANCE_A, [host, bound]))
    okapi.routes[REQUESTS] = ok({"requests": [], "totalRecords": 0})

    states = work_items(WORK, *clients).folio_states

    assert states is not None
    assert states[SUPPRESSED].location == ResolvedLocation(
        OPEN_SHELVES, "Medical collection"
    )
