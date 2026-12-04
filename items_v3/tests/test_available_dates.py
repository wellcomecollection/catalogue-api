"""The available-dates rules, ported from v2's SierraItemUpdater."""

import time
from datetime import UTC, date, datetime, timedelta

import pytest
from folio_inventory.models import FolioEnrichedItem

from available_dates import available_dates, deepstore_dates, library_dates, venue
from models import DEEPSTORE, LIBRARY, AvailabilitySlot, FolioItemState


def slots(first: date, count: int, *, hours: str = "10:00") -> list[AvailabilitySlot]:
    days = [first + timedelta(days=i) for i in range(count)]
    return [
        AvailabilitySlot(
            f"{d.isoformat()}T{hours}:00.000Z", f"{d.isoformat()}T18:00:00.000Z"
        )
        for d in days
    ]


def state(
    library_name: str | None, *, location_code: str | None = "sgser"
) -> FolioItemState:
    location = (
        {"code": location_code, "libraryName": library_name} if location_code else {}
    )
    item = FolioEnrichedItem.model_validate(
        {"id": "i1", "status": "Available", "location": {"location": location}}
    )
    return FolioItemState(item, None, held=False)


# Tuesday 1 December 2026, a library opening day, in winter: London is UTC.
TUESDAY = date(2026, 12, 1)
LIBRARY_SLOTS = slots(TUESDAY, 30)


def test_before_the_cutoff_the_next_opening_is_offered() -> None:
    now = datetime(2026, 12, 1, 9, 59, tzinfo=UTC)

    assert library_dates(LIBRARY_SLOTS, now) == LIBRARY_SLOTS[1:]


def test_from_the_cutoff_the_next_opening_is_too_soon() -> None:
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)

    assert library_dates(LIBRARY_SLOTS, now) == LIBRARY_SLOTS[2:]


def test_on_a_day_the_library_is_closed_the_next_opening_is_too_soon() -> None:
    # Monday 30 November in the afternoon; the first opening is Tuesday.
    now = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)

    assert library_dates(LIBRARY_SLOTS, now) == LIBRARY_SLOTS[1:]


def test_on_a_closed_day_before_the_cutoff_too() -> None:
    now = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)

    assert library_dates(LIBRARY_SLOTS, now) == LIBRARY_SLOTS[1:]


def test_the_cutoff_is_ten_oclock_in_london_in_summer() -> None:
    summer = slots(date(2026, 7, 1), 5, hours="09:00")
    # 09:30 UTC is 10:30 in London (BST), so past the cutoff.
    now = datetime(2026, 7, 1, 9, 30, tzinfo=UTC)

    assert library_dates(summer, now) == summer[2:]


def test_deepstore_items_are_offered_library_openings_after_ten_working_days() -> None:
    # Deepstore works weekdays only; its tenth working day from now is the 11th slot.
    deepstore = [
        s for s in slots(TUESDAY, 30) if date.fromisoformat(s.date).weekday() < 5
    ]
    delivered = deepstore[10].date

    offered = deepstore_dates(LIBRARY_SLOTS, deepstore)

    assert offered == [s for s in LIBRARY_SLOTS if s.date > delivered]
    assert offered[0].date > delivered


def test_no_library_opening_times_means_no_dates() -> None:
    now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    assert library_dates([], now) == []


def test_too_few_deepstore_opening_times_means_no_dates() -> None:
    # v2 fails here; no dates is the safer answer.
    assert deepstore_dates(LIBRARY_SLOTS, slots(TUESDAY, 10)) == []


@pytest.mark.parametrize(
    ("library_name", "expected"),
    [
        ("Offsite (DS)", DEEPSTORE),
        ("Closed stores", LIBRARY),
        ("Open shelves", LIBRARY),
        (None, LIBRARY),
    ],
)
def test_deepstore_is_the_offsite_ds_library(
    library_name: str | None, expected: str
) -> None:
    assert venue(state(library_name)) == expected


def test_an_item_without_a_location_gets_no_dates() -> None:
    now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    opening_times = {LIBRARY: LIBRARY_SLOTS}

    assert (
        available_dates(state("Closed stores", location_code=None), opening_times, now)
        is None
    )


def test_available_dates_picks_the_rule_by_venue() -> None:
    now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    deepstore = slots(TUESDAY, 20)
    opening_times = {LIBRARY: LIBRARY_SLOTS, DEEPSTORE: deepstore}

    assert (
        available_dates(state("Closed stores"), opening_times, now) == LIBRARY_SLOTS[1:]
    )
    assert available_dates(
        state("Offsite (DS)"), opening_times, now
    ) == deepstore_dates(LIBRARY_SLOTS, deepstore)


def test_slots_serialise_as_v2_does() -> None:
    slot = AvailabilitySlot("2026-12-01T10:00:00.000Z", "2026-12-01T18:00:00.000Z")

    assert slot.to_json() == {
        "from": "2026-12-01T10:00:00.000Z",
        "to": "2026-12-01T18:00:00.000Z",
    }


def test_a_naive_now_is_refused() -> None:
    # Naive times would be read in the Lambda's own time zone.
    with pytest.raises(ValueError, match="timezone-aware"):
        library_dates(LIBRARY_SLOTS, datetime(2026, 12, 1, 9, 0))


def test_the_cutoff_does_not_depend_on_the_lambdas_time_zone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 09:30 UTC in summer is 10:30 in London whatever the host's zone.
    summer = slots(date(2026, 7, 1), 5, hours="09:00")
    now = datetime(2026, 7, 1, 9, 30, tzinfo=UTC)
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    try:
        assert library_dates(summer, now) == summer[2:]
    finally:
        monkeypatch.undo()
        time.tzset()


def test_slot_dates_are_dates_at_the_venue() -> None:
    # 23:30 UTC on 1 July is 00:30 on 2 July in London (BST).
    late = AvailabilitySlot("2026-07-01T23:30:00.000Z", "2026-07-02T01:00:00.000Z")

    assert late.date == "2026-07-02"
    assert slots(TUESDAY, 1)[0].date == "2026-12-01"
