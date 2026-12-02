"""A work's items from the catalogue API, with the live FOLIO state of those FOLIO
holds, and the venues' opening times fetched alongside."""

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from clients.catalogue_api import CatalogueApiClient
from clients.content_api import ContentApiClient
from folio_client import FolioClient
from models import Availability, FolioItemState, Items

FOLIO_INSTANCE = "folio-instance"
FOLIO_ITEM = "folio-item"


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
) -> Items:
    """The work's items and the FOLIO state of each one FOLIO holds. A work that
    isn't visible raises before any FOLIO call. A merged work can carry several
    FOLIO instances, so they are all fetched together."""
    catalogue_work = catalogue.visible_work(work_id)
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
            library_name=location.get("libraryName"),
            held=folio_item["id"] in held,
        )
    return Items(catalogue_items, folio_states=states)


def fetch_availability(
    work_id: str,
    catalogue: CatalogueApiClient,
    folio: FolioClient,
    content: ContentApiClient,
) -> Availability:
    """Opening times don't depend on the work, so they are fetched alongside the
    catalogue and FOLIO calls rather than after them, as v2 does."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        opening_times = pool.submit(content.opening_times)
        items = pool.submit(work_items, work_id, catalogue, folio)
        return Availability(items=items.result(), opening_times=opening_times.result())
