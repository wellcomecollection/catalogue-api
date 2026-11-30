"""A work's items from the catalogue API, with the live FOLIO state of those FOLIO holds."""

from dataclasses import dataclass
from typing import Any

from catalogue_api import CatalogueApiClient
from folio_client import FolioClient

FOLIO_INSTANCE = "folio-instance"
FOLIO_ITEM = "folio-item"


@dataclass(frozen=True)
class FolioItemState:
    status: str | None
    suppressed: bool
    location_code: str | None
    location_name: str | None
    held: bool


@dataclass(frozen=True)
class Items:
    # Every item on the work, physical and digital, as the catalogue API returns them.
    catalogue_items: list[dict[str, Any]]
    # Keyed by FOLIO item UUID.
    folio_states: dict[str, FolioItemState]


def identifier_values(record: dict[str, Any], identifier_type: str) -> list[str]:
    return [
        i["value"]
        for i in record.get("identifiers", [])
        if i.get("identifierType", {}).get("id") == identifier_type
    ]


def _effective_location(item: dict[str, Any]) -> dict[str, Any]:
    # items-and-holdings resolves temporary, then permanent, then holdings location.
    location = (item.get("location") or {}).get("location") or {}
    return location if isinstance(location, dict) else {}


def work_items(
    work_id: str, catalogue: CatalogueApiClient, folio: FolioClient
) -> Items | None:
    """The work's items and the FOLIO state of each one FOLIO holds. None when the
    work isn't visible in the catalogue. A merged work can carry several FOLIO
    instances, so they are all fetched together."""
    catalogue_work = catalogue.visible_work(work_id)
    if catalogue_work is None:
        return None
    catalogue_items: list[dict[str, Any]] = catalogue_work.get("items", [])

    # Only items the index has: the refresh never adds an item FOLIO gained since.
    catalogue_item_uuids = {
        item_uuid
        for item in catalogue_items
        for item_uuid in identifier_values(item, FOLIO_ITEM)
    }
    instances = folio.items_and_holdings(
        identifier_values(catalogue_work, FOLIO_INSTANCE)
    )
    folio_items = [
        i
        for r in instances
        for i in r.get("items", [])
        if i.get("id") in catalogue_item_uuids
    ]
    held = folio.open_request_item_ids([i["id"] for i in folio_items])

    states = {}
    for folio_item in folio_items:
        location = _effective_location(folio_item)
        states[folio_item["id"]] = FolioItemState(
            status=folio_item.get("status"),
            suppressed=bool(folio_item.get("suppressFromDiscovery", False)),
            location_code=location.get("code"),
            location_name=location.get("name"),
            held=folio_item["id"] in held,
        )
    return Items(catalogue_items, folio_states=states)
