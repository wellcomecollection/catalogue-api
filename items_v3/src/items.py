"""A work's items from the catalogue API, with the live FOLIO state of those FOLIO
holds, and the venues' opening times fetched alongside."""

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import structlog
from folio_inventory.item_status import shelved_items
from folio_inventory.locations import ResolvedLocation, resolve_locations
from folio_inventory.models import (
    FolioEnrichedInstance,
    FolioEnrichedItem,
    parse_inventory_records,
)

from clients.catalogue_api import CatalogueApiClient
from clients.content_api import ContentApiClient
from folio_client import FolioClient
from models import Availability, FolioItemState, Items

logger = structlog.get_logger(__name__)

FOLIO_INSTANCE = "folio-instance"
FOLIO_ITEM = "folio-item"


def identifier_values(record: dict[str, Any], identifier_type: str) -> list[str]:
    return [
        i["value"]
        for i in record.get("identifiers", [])
        if i.get("identifierType", {}).get("id") == identifier_type
    ]


def work_items(
    work_id: str, catalogue: CatalogueApiClient, folio: FolioClient
) -> Items:
    """The work's items and the FOLIO state of each one FOLIO holds. A work that
    isn't visible raises before any FOLIO call. A merged work can carry several
    FOLIO instances, so they are all fetched together."""
    catalogue_work = catalogue.visible_work(work_id)
    catalogue_items: list[dict[str, Any]] = catalogue_work.get("items", [])

    # Only items the index has: the update never adds an item FOLIO gained since.
    catalogue_item_uuids = {
        item_uuid
        for item in catalogue_items
        for item_uuid in identifier_values(item, FOLIO_ITEM)
    }
    fetch = parse_inventory_records(
        folio.items_and_holdings(identifier_values(catalogue_work, FOLIO_INSTANCE))
    )
    for rejected in fetch.rejected:
        # Its items keep their indexed state, as the pipeline keeps its last row.
        logger.warning(
            "Rejected FOLIO record",
            work_id=work_id,
            instance_id=rejected.instance_id,
            reason=rejected.reason,
        )

    found: dict[str, tuple[FolioEnrichedItem, ResolvedLocation | None]] = {}
    for record in fetch.records:
        instance = FolioEnrichedInstance.model_validate(record.data)
        # Per instance, so a bound-with item takes its host from its own instance.
        locations = resolve_locations(shelved_items(instance.items))
        for item in instance.items:
            if item.id in catalogue_item_uuids:
                found[item.id] = (item, locations.get(item.id))

    held = folio.open_request_item_ids(list(found))
    states = {
        item_id: FolioItemState(item, location, held=item_id in held)
        for item_id, (item, location) in found.items()
    }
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
