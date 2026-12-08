"""The fetch's parallelism, degradation, retries and deadline (platform#6656)."""

import threading
import time
import urllib.error
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from structlog.testing import capture_logs

from clients.catalogue_api import WorkNotFound
from folio_client import FolioError
from items import fetch_availability
from models import LIBRARY, Availability, AvailabilitySlot, Items, OpeningTimes
from request_budget import Deadline

WORK_ID = "a2239muq"
INSTANCE = "f7947c76-afff-5622-8e71-92a76b656cf7"
ITEM = "1c6a9c74-e12e-5c80-9e59-a5a5cff9d4c8"
SLOT = AvailabilitySlot("2026-12-01T10:00:00.000Z", "2026-12-01T18:00:00.000Z")
OPENING_TIMES = {LIBRARY: [SLOT]}

CATALOGUE_ITEM = {
    "id": "v9m3ewes",
    "identifiers": [{"identifierType": {"id": "folio-item"}, "value": ITEM}],
    "locations": [],
    "type": "Item",
}
WORK = {
    "id": WORK_ID,
    "identifiers": [{"identifierType": {"id": "folio-instance"}, "value": INSTANCE}],
    "items": [CATALOGUE_ITEM],
}
RECORD = {
    "instanceId": INSTANCE,
    "holdings": [{"id": "h"}],
    "items": [{"id": ITEM, "holdingsRecordId": "h", "status": "Available"}],
}


def server_error() -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://upstream", 503, "Unavailable", {}, None)  # type: ignore[arg-type]


class Fakes:
    """The three clients. Each call takes its next outcome from a queue: a value,
    an exception to raise, or a callable to run first."""

    def __init__(self) -> None:
        self.outcomes: dict[str, list[Any]] = {
            "visible_work": [WORK],
            "opening_times": [OPENING_TIMES],
            "items_and_holdings": [[RECORD]],
            "held_item_ids": [set()],
        }
        self.calls: dict[str, int] = {name: 0 for name in self.outcomes}

    def _next(self, name: str) -> Any:
        self.calls[name] += 1
        queue = self.outcomes[name]
        outcome = queue.pop(0) if len(queue) > 1 else queue[0]
        if callable(outcome):
            outcome = outcome()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def visible_work(self, work_id: str) -> dict[str, Any]:
        result = self._next("visible_work")
        if result is None:
            raise WorkNotFound(work_id)
        return result  # type: ignore[no-any-return]

    def opening_times(self) -> OpeningTimes:
        return self._next("opening_times")  # type: ignore[no-any-return]

    def items_and_holdings(self, instance_ids: list[str]) -> list[dict]:
        return self._next("items_and_holdings")  # type: ignore[no-any-return]

    def held_item_ids(self, instance_ids: list[str]) -> set[str]:
        return self._next("held_item_ids")  # type: ignore[no-any-return]


def after(barrier: threading.Barrier, value: Any) -> Callable[[], Any]:
    """Returns ``value`` once the other party reaches the barrier too."""

    def wait_then_return() -> Any:
        barrier.wait()
        return value

    return wait_then_return


@pytest.fixture
def fakes() -> Fakes:
    return Fakes()


@pytest.fixture
def hang() -> Iterator[Callable[[], None]]:
    """A call that blocks until the test ends, as a hung upstream does."""
    release = threading.Event()

    def hung() -> None:
        release.wait(10)

    yield hung
    release.set()


def fetch(fakes: Fakes, seconds: float = 5) -> Availability:
    return fetch_availability(
        WORK_ID,
        fakes,  # type: ignore[arg-type]
        lambda: fakes,  # type: ignore[arg-type, return-value]
        lambda: fakes,  # type: ignore[arg-type, return-value]
        Deadline(seconds),
    )


def unconfigured() -> Any:
    # As runtime's factories do when a setting is missing.
    raise KeyError("FOLIO_SSM_PREFIX")


def test_a_full_fetch(fakes: Fakes) -> None:
    result = fetch(fakes)

    assert result.items.catalogue_items == [CATALOGUE_ITEM]
    assert result.items.folio_states is not None
    assert set(result.items.folio_states) == {ITEM}
    assert result.opening_times == OPENING_TIMES


@pytest.mark.parametrize(
    ("records", "warned"), [([RECORD], False), ([], True)], ids=["all", "none"]
)
def test_items_the_tenant_does_not_return_are_logged(
    fakes: Fakes, records: list[dict], warned: bool
) -> None:
    # As from a tenant whose ids differ from the index's: no error, just no match.
    fakes.outcomes["items_and_holdings"] = [records]

    with capture_logs() as logs:
        result = fetch(fakes)

    assert set(result.items.folio_states or {}) == (set() if warned else {ITEM})
    not_found = [e for e in logs if e["event"] == "FOLIO items not found"]
    assert not_found == (
        [
            {
                "event": "FOLIO items not found",
                "found": 0,
                "of": 1,
                "log_level": "warning",
            }
        ]
        if warned
        else []
    )


def test_opening_times_are_fetched_in_parallel_with_the_work(fakes: Fakes) -> None:
    # Each waits for the other, so they only finish if both are in flight at once.
    barrier = threading.Barrier(2, timeout=5)
    fakes.outcomes["visible_work"] = [after(barrier, WORK)]
    fakes.outcomes["opening_times"] = [after(barrier, OPENING_TIMES)]

    assert fetch(fakes).opening_times == OPENING_TIMES


def test_the_two_folio_calls_run_in_parallel(fakes: Fakes) -> None:
    barrier = threading.Barrier(2, timeout=5)
    fakes.outcomes["items_and_holdings"] = [after(barrier, [RECORD])]
    fakes.outcomes["held_item_ids"] = [after(barrier, {ITEM})]

    states = fetch(fakes).items.folio_states

    assert states is not None
    assert states[ITEM].held


def test_a_work_that_is_not_visible_raises(fakes: Fakes) -> None:
    # The handler answers 404 or 410 from the exception.
    fakes.outcomes["visible_work"] = [None]

    with pytest.raises(WorkNotFound):
        fetch(fakes)
    assert fakes.calls["visible_work"] == 1
    assert fakes.calls["items_and_holdings"] == 0


@pytest.mark.parametrize(
    "error",
    [
        FolioError("items-and-holdings failed (500)", 500),
        # A partial batch: more open requests than one page holds.
        FolioError("requests lookup truncated (1000 of 1001)", 200),
        urllib.error.URLError("connection refused"),
    ],
    ids=["5xx", "truncated", "unreachable"],
)
def test_a_folio_failure_leaves_every_item_as_indexed(
    fakes: Fakes, error: Exception
) -> None:
    fakes.outcomes["held_item_ids"] = [error]

    result = fetch(fakes)

    assert result.items == Items([CATALOGUE_ITEM], folio_states=None)
    # The opening times are still read, though no item will use them.
    assert result.opening_times == OPENING_TIMES


def test_a_content_api_failure_leaves_no_opening_times(fakes: Fakes) -> None:
    fakes.outcomes["opening_times"] = [server_error()]

    result = fetch(fakes)

    assert result.opening_times is None
    assert result.items.folio_states is not None


def test_a_catalogue_api_failure_raises(fakes: Fakes) -> None:
    # The work is the one thing the response can't do without: the handler's 500.
    fakes.outcomes["visible_work"] = [server_error()]

    with pytest.raises(urllib.error.HTTPError):
        fetch(fakes)
    assert fakes.calls["visible_work"] == 2


@pytest.mark.parametrize(
    "call", ["visible_work", "opening_times", "items_and_holdings", "held_item_ids"]
)
def test_a_transient_failure_is_retried_once(fakes: Fakes, call: str) -> None:
    good = fakes.outcomes[call][0]
    fakes.outcomes[call] = [server_error(), good]

    result = fetch(fakes)

    assert fakes.calls[call] == 2
    assert result.items.folio_states is not None
    assert result.opening_times is not None


def test_a_client_error_is_not_retried(fakes: Fakes) -> None:
    fakes.outcomes["items_and_holdings"] = [FolioError("bad request (400)", 400)]

    assert fetch(fakes).items.folio_states is None
    assert fakes.calls["items_and_holdings"] == 1


def test_a_hung_folio_call_degrades_by_the_deadline(
    fakes: Fakes, hang: Callable[[], None]
) -> None:
    fakes.outcomes["items_and_holdings"] = [hang]

    start = time.monotonic()
    result = fetch(fakes, seconds=0.3)

    assert time.monotonic() - start < 1
    assert result.items.folio_states is None
    assert result.opening_times == OPENING_TIMES


def test_a_hung_content_api_call_degrades_by_the_deadline(
    fakes: Fakes, hang: Callable[[], None]
) -> None:
    fakes.outcomes["opening_times"] = [hang]

    start = time.monotonic()
    result = fetch(fakes, seconds=0.3)

    assert time.monotonic() - start < 1
    assert result.opening_times is None
    assert result.items.folio_states is not None


def test_a_hung_folio_client_build_degrades_by_the_deadline(
    fakes: Fakes, hang: Callable[[], None]
) -> None:
    # As a slow SSM read of the tenant's settings would.
    def slow_client() -> Fakes:
        hang()
        return fakes

    start = time.monotonic()
    result = fetch_availability(
        WORK_ID,
        fakes,  # type: ignore[arg-type]
        slow_client,  # type: ignore[arg-type]
        lambda: fakes,  # type: ignore[arg-type, return-value]
        Deadline(0.3),
    )

    assert time.monotonic() - start < 1
    assert result.items.folio_states is None
    assert result.opening_times == OPENING_TIMES


def test_a_hung_catalogue_api_call_raises_by_the_deadline(
    fakes: Fakes, hang: Callable[[], None]
) -> None:
    fakes.outcomes["visible_work"] = [hang]

    start = time.monotonic()
    with pytest.raises(TimeoutError):
        fetch(fakes, seconds=0.3)
    assert time.monotonic() - start < 1


def test_missing_folio_settings_degrade_like_a_folio_failure(fakes: Fakes) -> None:
    result = fetch_availability(
        WORK_ID,
        fakes,  # type: ignore[arg-type]
        unconfigured,
        lambda: fakes,  # type: ignore[arg-type, return-value]
        Deadline(5),
    )

    assert result.items == Items([CATALOGUE_ITEM], folio_states=None)
    assert result.opening_times == OPENING_TIMES


def test_a_work_without_folio_ids_needs_no_folio_settings(fakes: Fakes) -> None:
    fakes.outcomes["visible_work"] = [{**WORK, "identifiers": []}]

    result = fetch_availability(
        WORK_ID,
        fakes,  # type: ignore[arg-type]
        unconfigured,
        lambda: fakes,  # type: ignore[arg-type, return-value]
        Deadline(5),
    )

    # Not degraded: there was nothing to ask FOLIO.
    assert result.items.folio_states == {}


def test_missing_content_api_settings_leave_no_opening_times(fakes: Fakes) -> None:
    result = fetch_availability(
        WORK_ID,
        fakes,  # type: ignore[arg-type]
        lambda: fakes,  # type: ignore[arg-type, return-value]
        unconfigured,
        Deadline(5),
    )

    assert result.opening_times is None
    assert result.items.folio_states is not None
