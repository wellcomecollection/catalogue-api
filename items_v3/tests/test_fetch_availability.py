"""Opening times are fetched alongside the work's items, not after them."""

import threading
from typing import Any

import pytest

from clients.catalogue_api import WorkNotFound
from items import fetch_availability
from models import LIBRARY, Availability, AvailabilitySlot, Items

SLOT = AvailabilitySlot("2026-12-01T10:00:00.000Z", "2026-12-01T18:00:00.000Z")


class Fakes:
    """Each fake waits at a shared barrier, so they only finish if both are in
    flight at once."""

    def __init__(self, work: dict[str, Any] | None):
        self.barrier = threading.Barrier(2, timeout=5)
        self.work = work

    def opening_times(self) -> dict[str, list[AvailabilitySlot]]:
        self.barrier.wait()
        return {LIBRARY: [SLOT]}

    def visible_work(self, work_id: str) -> dict[str, Any]:
        self.barrier.wait()
        if self.work is None:
            raise WorkNotFound(work_id)
        return self.work

    def items_and_holdings(self, instance_ids: list[str]) -> list[dict]:
        return []

    def open_request_item_ids(self, item_ids: list[str]) -> set[str]:
        return set()


def test_opening_times_are_fetched_in_parallel_with_the_items() -> None:
    fakes = Fakes({"id": "a2239muq", "identifiers": [], "items": []})

    result = fetch_availability("a2239muq", fakes, fakes, fakes)  # type: ignore[arg-type]

    assert result == Availability(
        items=Items(catalogue_items=[], folio_states={}),
        opening_times={LIBRARY: [SLOT]},
    )


def test_a_work_that_is_not_visible_raises() -> None:
    # The handler answers 404 or 410 from the exception.
    fakes = Fakes(None)

    with pytest.raises(WorkNotFound):
        fetch_availability("a2239muq", fakes, fakes, fakes)  # type: ignore[arg-type]


def test_a_failure_on_either_path_is_raised() -> None:
    # Degrading instead is platform#6656.
    fakes = Fakes({"id": "a2239muq", "identifiers": [], "items": []})

    def fail() -> dict[str, list[AvailabilitySlot]]:
        fakes.barrier.wait()
        raise RuntimeError("content API down")

    fakes.opening_times = fail  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="content API down"):
        fetch_availability("a2239muq", fakes, fakes, fakes)  # type: ignore[arg-type]
