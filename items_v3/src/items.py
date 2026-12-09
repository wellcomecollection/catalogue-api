"""A work's items from the catalogue API, with the live FOLIO state of those FOLIO
holds, and the venues' opening times fetched alongside, all within the request's
budget (platform#6656)."""

import contextvars
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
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
from models import Availability, FolioItemState, Items, OpeningTimes
from request_budget import Deadline, wait, with_retry

logger = structlog.get_logger(__name__)

# Upstream names, for logs.
CATALOGUE_API = "catalogue-api"
FOLIO = "folio"
CONTENT_API = "content-api"

FOLIO_INSTANCE = "folio-instance"
FOLIO_ITEM = "folio-item"


def identifier_values(record: dict[str, Any], identifier_type: str) -> list[str]:
    return [
        i["value"]
        for i in record.get("identifiers", [])
        if i.get("identifierType", {}).get("id") == identifier_type
    ]


def _submit[T](
    pool: ThreadPoolExecutor, call: Callable[[], T], deadline: Deadline, upstream: str
) -> Future[T]:
    # In a copy of the context, so the thread's logs carry the request's work id.
    context = contextvars.copy_context()
    return pool.submit(context.run, with_retry, call, deadline, upstream)


def folio_states(
    catalogue_work: dict[str, Any],
    folio_client: Callable[[], FolioClient],
    pool: ThreadPoolExecutor,
    deadline: Deadline,
) -> dict[str, FolioItemState]:
    """The FOLIO state of each catalogue item FOLIO holds. A merged work can carry
    several FOLIO instances, so they are all fetched together. Both calls need only
    the instance ids, so they run in parallel.

    The client is built only once there is something to ask FOLIO, so a work with
    no FOLIO ids needs no FOLIO settings, and missing settings degrade like any
    other FOLIO failure."""
    instance_ids = identifier_values(catalogue_work, FOLIO_INSTANCE)
    # Only items the index has: the update never adds an item FOLIO gained since.
    catalogue_item_uuids = {
        item_uuid
        for item in catalogue_work.get("items", [])
        for item_uuid in identifier_values(item, FOLIO_ITEM)
    }
    if not instance_ids or not catalogue_item_uuids:
        return {}
    folio = wait(_submit(pool, folio_client, deadline, FOLIO), deadline)

    records = _submit(
        pool, lambda: folio.items_and_holdings(instance_ids), deadline, FOLIO
    )
    held = _submit(pool, lambda: folio.held_item_ids(instance_ids), deadline, FOLIO)

    fetch = parse_inventory_records(wait(records, deadline))
    for rejected in fetch.rejected:
        # Its items keep their indexed state, as the pipeline keeps its last row.
        logger.warning(
            "Rejected FOLIO record",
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

    # Unmatched items are returned as indexed without an error, e.g. from a tenant
    # whose ids differ from the index's.
    if len(found) < len(catalogue_item_uuids):
        logger.warning(
            "FOLIO items not found", found=len(found), of=len(catalogue_item_uuids)
        )
    held_ids = wait(held, deadline)
    return {
        item_id: FolioItemState(item, location, held=item_id in held_ids)
        for item_id, (item, location) in found.items()
    }


def fetch_availability(
    work_id: str,
    catalogue: CatalogueApiClient,
    folio_client: Callable[[], FolioClient],
    content_client: Callable[[], ContentApiClient],
    deadline: Deadline,
) -> Availability:
    """The work's items, their FOLIO state and the opening times, by the deadline.

    Opening times don't depend on the work, so they are fetched alongside the
    catalogue and FOLIO calls rather than after them, as v2 does. The work is the
    one thing the response can't do without, so a failure to read it raises, as
    WorkNotFound or WorkGone where the handler answers 404 or 410. A FOLIO or
    content API failure, or one that runs out of time, degrades instead. Their
    clients are passed as factories so that includes failing to build them, as
    when their settings are missing.
    """
    pool = ThreadPoolExecutor(max_workers=4)
    try:
        opening_times = _submit(
            pool, lambda: content_client().opening_times(), deadline, CONTENT_API
        )
        work = _submit(
            pool, lambda: catalogue.visible_work(work_id), deadline, CATALOGUE_API
        )
        catalogue_work = wait(work, deadline)

        states: dict[str, FolioItemState] | None
        try:
            states = folio_states(catalogue_work, folio_client, pool, deadline)
        except Exception as error:
            _log_degraded(FOLIO, error)
            states = None

        times: OpeningTimes | None
        try:
            times = wait(opening_times, deadline)
        except Exception as error:
            _log_degraded(CONTENT_API, error)
            times = None
    finally:
        # Don't wait for a call that ran out of time; its result is unused.
        pool.shutdown(wait=False, cancel_futures=True)

    items = Items(catalogue_work.get("items", []), folio_states=states)
    return Availability(items=items, opening_times=times)


def _log_degraded(upstream: str, error: Exception) -> None:
    logger.warning(
        "Upstream failed, response degraded",
        upstream=upstream,
        # A TimeoutError here is the deadline, not a call's own timeout.
        error=repr(error),
    )
