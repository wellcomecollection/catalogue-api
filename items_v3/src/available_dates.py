"""The dates a requestable item can be viewed, ported from the v2 items service."""

from datetime import datetime

from models import (
    DEEPSTORE,
    LIBRARY,
    VENUE_TIME_ZONE,
    AvailabilitySlot,
    FolioItemState,
    OpeningTimes,
)

# The FOLIO library taken to hold deepstore, standing in for Sierra's harop and
# hgboo. Assumed, pending confirmation with Collections Information.
DEEPSTORE_LIBRARY = "Offsite (DS)"

# A request made before this hour at the venue can be fetched for the next opening.
SAME_DAY_CUTOFF_HOUR = 10
# Deepstore takes ten working days to deliver an item to the library.
DEEPSTORE_LEAD_DAYS = 10


def venue(state: FolioItemState) -> str:
    location = state.item.effective_location
    library = location.library_name if location else None
    return DEEPSTORE if library == DEEPSTORE_LIBRARY else LIBRARY


def library_dates(
    library: list[AvailabilitySlot], now: datetime
) -> list[AvailabilitySlot]:
    """After the cutoff, or on a day the library is closed, the first opening is
    too soon."""
    if now.tzinfo is None:
        # A naive time would be read in the Lambda's own time zone.
        raise ValueError("now must be timezone-aware")
    if not library:
        return []
    at_venue = now.astimezone(VENUE_TIME_ZONE)
    open_today = at_venue.date().isoformat() == library[0].date
    if at_venue.hour < SAME_DAY_CUTOFF_HOUR or not open_today:
        return library[1:]
    return library[2:]


def deepstore_dates(
    library: list[AvailabilitySlot], deepstore: list[AvailabilitySlot]
) -> list[AvailabilitySlot]:
    """The library's openings after deepstore's tenth working day from now."""
    if len(deepstore) <= DEEPSTORE_LEAD_DAYS:
        return []
    delivered = deepstore[DEEPSTORE_LEAD_DAYS].date
    return [slot for slot in library if slot.date > delivered]


def available_dates(
    state: FolioItemState, opening_times: OpeningTimes, now: datetime
) -> list[AvailabilitySlot] | None:
    """The item's available dates, or None when it has no location, as v2 leaves
    them unset. The caller decides whether the item is requestable."""
    if state.item.effective_location is None:
        return None
    library = opening_times.get(LIBRARY, [])
    if venue(state) == DEEPSTORE:
        return deepstore_dates(library, opening_times.get(DEEPSTORE, []))
    return library_dates(library, now)
