"""The response's items: the catalogue's, with access conditions updated from FOLIO's
live state and available dates on the requestable ones (platform#6654)."""

from datetime import datetime
from typing import Any

from folio_inventory.access_rules import AccessResult, FolioItemData, evaluate
from folio_inventory.item_status import is_on_order, is_shown

from available_dates import available_dates
from display import access_condition
from items import FOLIO_ITEM, identifier_values
from models import Availability, FolioItemState

# v2's requestable statuses (DisplayItemOps.isRequestable), less its "no status":
# FOLIO statuses come from our own table, so a missing one is a gap, not a yes.
REQUESTABLE_STATUSES = {"Open", "OpenWithAdvisory", "Restricted"}

# For an item suppressed or Order closed since the last reindex.
NOT_REQUESTABLE = AccessResult(method="NotRequestable", status=None, note=None)

# The pipeline's location type for an item indexed while on order.
ON_ORDER_LOCATION_TYPE = "on-order"


def access_result(state: FolioItemState) -> AccessResult | None:
    """The item's live access condition, or None to keep the indexed one
    when it can't work one out."""
    if not is_shown(state.item):
        return NOT_REQUESTABLE
    # On order, or a location the pipeline doesn't type: it gives no access condition.
    if is_on_order(state.item) or state.location is None:
        return None
    return evaluate(
        FolioItemData.from_item(
            state.item, state.location.location_type, open_request=state.held
        )
    )


def is_requestable(result: AccessResult) -> bool:
    return result.method == "OnlineRequest" and result.status in REQUESTABLE_STATUSES


def updated_items(availability: Availability, now: datetime) -> list[dict[str, Any]]:
    """Every catalogue item in catalogue order. Items FOLIO doesn't return are as indexed."""
    return [
        _update(item, availability, now) for item in availability.items.catalogue_items
    ]


def _update(
    item: dict[str, Any], availability: Availability, now: datetime
) -> dict[str, Any]:
    states = availability.items.folio_states or {}
    state = next(
        (
            states[uuid]
            for uuid in identifier_values(item, FOLIO_ITEM)
            if uuid in states
        ),
        None,
    )
    result = access_result(state) if state else None
    if state is None or result is None:
        return item

    locations = item.get("locations", [])
    # As v2, only an existing physical location is updated; none is added.
    if not any(_is_updatable(loc) for loc in locations):
        return item
    condition = access_condition(result)
    updated = {
        **item,
        "locations": [
            {**loc, "accessConditions": [condition]} if _is_updatable(loc) else loc
            for loc in locations
        ],
    }
    if is_requestable(result) and availability.opening_times is not None:
        dates = available_dates(state, availability.opening_times, now)
        if dates is not None:
            updated["availableDates"] = [slot.to_json() for slot in dates]
    return updated


def _is_updatable(location: dict[str, Any]) -> bool:
    # An on-order location has no shelfmark or real label; the reindex replaces it.
    return (
        location.get("type") == "PhysicalLocation"
        and location.get("locationType", {}).get("id") != ON_ORDER_LOCATION_TYPE
    )
