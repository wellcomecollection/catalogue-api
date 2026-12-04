"""The update: catalogue items with access conditions from FOLIO's live state."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from folio_inventory.access_rules import AccessResult, notes
from folio_inventory.locations import (
    CLOSED_STORES,
    CLOSED_STORES_LABEL,
    ResolvedLocation,
)
from folio_inventory.models import FolioEnrichedItem

from available_dates import deepstore_dates, library_dates
from models import (
    DEEPSTORE,
    LIBRARY,
    Availability,
    AvailabilitySlot,
    FolioItemState,
    Items,
)
from update import is_requestable, updated_items

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
LIBRARY_SLOTS = [
    AvailabilitySlot(f"{d}T10:00:00.000Z", f"{d}T18:00:00.000Z")
    for d in (date(2026, 12, 1) + timedelta(days=i) for i in range(30))
]
DEEPSTORE_SLOTS = LIBRARY_SLOTS[:20]
OPENING_TIMES = {LIBRARY: LIBRARY_SLOTS, DEEPSTORE: DEEPSTORE_SLOTS}

CLOSED_STORES_LOCATION = ResolvedLocation(CLOSED_STORES, CLOSED_STORES_LABEL)

INDEXED_CONDITION = {
    "method": {
        "id": "online-request",
        "type": "AccessMethod",
        "label": "Online request",
    },
    "status": {"id": "open", "type": "AccessStatus", "label": "Open"},
    "type": "AccessCondition",
}


def catalogue_item(uuid: str | None, location_type: str = "PhysicalLocation") -> dict:
    identifiers = (
        [{"identifierType": {"id": "folio-item"}, "value": uuid}] if uuid else []
    )
    return {
        "id": f"cat-{uuid}",
        "identifiers": identifiers,
        "locations": [
            {
                "label": "Closed stores",
                "accessConditions": [INDEXED_CONDITION],
                "type": location_type,
            }
        ],
        "type": "Item",
    }


def folio_state(
    uuid: str,
    *,
    status: str = "Available",
    code: str = "ONLINE REQUEST",
    library: str = "Closed stores",
    suppressed: bool = False,
    held: bool = False,
    location: ResolvedLocation | None = CLOSED_STORES_LOCATION,
) -> FolioItemState:
    item = FolioEnrichedItem.model_validate(
        {
            "id": uuid,
            "status": status,
            "suppressFromDiscovery": suppressed,
            "statisticalCodes": [{"code": code}],
            "permanentLoanType": "Can circulate",
            "location": {"location": {"code": "sgser", "libraryName": library}},
        }
    )
    return FolioItemState(item, location, held=held)


def update(items: list[dict], states: list[FolioItemState]) -> list[dict[str, Any]]:
    availability = Availability(
        items=Items(items, folio_states={s.item.id: s for s in states}),
        opening_times=OPENING_TIMES,
    )
    return updated_items(availability, NOW)


def condition(item: dict[str, Any]) -> dict[str, Any]:
    [location] = item["locations"]
    [only] = location["accessConditions"]
    assert isinstance(only, dict)
    return only


def dates(slots: list[AvailabilitySlot]) -> list[dict[str, str]]:
    return [s.to_json() for s in slots]


def test_a_requestable_item_gets_its_condition_and_library_dates() -> None:
    [item] = update([catalogue_item("a")], [folio_state("a")])

    assert condition(item) == INDEXED_CONDITION
    assert item["availableDates"] == dates(library_dates(LIBRARY_SLOTS, NOW))


def test_a_deepstore_item_gets_deepstore_dates() -> None:
    [item] = update([catalogue_item("a")], [folio_state("a", library="Offsite (DS)")])

    assert item["availableDates"] == dates(
        deepstore_dates(LIBRARY_SLOTS, DEEPSTORE_SLOTS)
    )


def test_an_item_held_by_another_reader_is_unavailable_without_dates() -> None:
    [item] = update([catalogue_item("a")], [folio_state("a", held=True)])

    assert condition(item) == {
        "method": {
            "id": "not-requestable",
            "type": "AccessMethod",
            "label": "Not requestable",
        },
        "status": {
            "id": "temporarily-unavailable",
            "type": "AccessStatus",
            "label": "Temporarily unavailable",
        },
        "note": notes()["in-use"],
        "type": "AccessCondition",
    }
    assert "availableDates" not in item


def test_a_restricted_item_is_requestable_so_gets_dates() -> None:
    [item] = update([catalogue_item("a")], [folio_state("a", code="RESTRICTED")])

    assert condition(item)["status"]["id"] == "restricted"
    assert "availableDates" in item


@pytest.mark.parametrize(
    "state",
    [
        folio_state("a", suppressed=True),
        folio_state("a", status="Order closed"),
    ],
    ids=["suppressed", "order-closed"],
)
def test_an_item_the_next_reindex_will_drop_is_not_requestable(
    state: FolioItemState,
) -> None:
    # v2 would recompute it as if nothing had changed, which can leave it requestable.
    [item] = update([catalogue_item("a")], [state])

    assert condition(item) == {
        "method": {
            "id": "not-requestable",
            "type": "AccessMethod",
            "label": "Not requestable",
        },
        "type": "AccessCondition",
    }
    assert "availableDates" not in item


@pytest.mark.parametrize(
    "state",
    [
        folio_state("a", status="On order"),
        # A location the pipeline doesn't type, so it gives no access condition.
        folio_state("a", location=None),
    ],
    ids=["on-order", "untyped-location"],
)
def test_without_a_live_condition_the_item_is_left_as_indexed(
    state: FolioItemState,
) -> None:
    indexed = catalogue_item("a")

    assert update([indexed], [state]) == [indexed]


def test_items_folio_does_not_return_are_left_as_indexed() -> None:
    indexed = [catalogue_item("missing"), catalogue_item(None)]

    assert update(indexed, []) == indexed


def test_only_a_physical_location_is_updated() -> None:
    digital = catalogue_item("a", location_type="DigitalLocation")

    assert update([digital], [folio_state("a", held=True)]) == [digital]


def test_an_item_indexed_on_order_is_left_as_indexed_once_received() -> None:
    # The pipeline's on-order location: no shelfmark, label or access conditions.
    indexed = {
        "id": "cat-a",
        "identifiers": [{"identifierType": {"id": "folio-item"}, "value": "a"}],
        "locations": [
            {
                "locationType": {
                    "id": "on-order",
                    "label": "On order",
                    "type": "LocationType",
                },
                "label": "Ordered for Wellcome Collection",
                "accessConditions": [],
                "type": "PhysicalLocation",
            }
        ],
        "type": "Item",
    }

    # Received and requestable in FOLIO since.
    assert update([indexed], [folio_state("a")]) == [indexed]


def test_items_keep_catalogue_order() -> None:
    items = [catalogue_item("b"), catalogue_item(None), catalogue_item("a")]

    updated = update(items, [folio_state("a"), folio_state("b")])

    assert [i["id"] for i in updated] == ["cat-b", "cat-None", "cat-a"]


@pytest.mark.parametrize(
    ("method", "status", "requestable"),
    [
        ("OnlineRequest", "Open", True),
        ("OnlineRequest", "OpenWithAdvisory", True),
        ("OnlineRequest", "Restricted", True),
        # v2 counts this as requestable; no FOLIO rule produces it.
        ("OnlineRequest", None, False),
        ("OnlineRequest", "TemporarilyUnavailable", False),
        ("ManualRequest", "Open", False),
    ],
)
def test_requestable_is_an_online_request_with_a_requestable_status(
    method: str, status: str | None, requestable: bool
) -> None:
    assert is_requestable(AccessResult(method, status, None)) is requestable
