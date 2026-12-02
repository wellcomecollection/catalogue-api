"""The data the service fetches and computes, shared by the clients, the fetch and
the rules so none of them imports another for a type."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

VENUE_TIME_ZONE = ZoneInfo("Europe/London")

# Venue keys in OpeningTimes: the Content API venue titles, lowercased.
LIBRARY = "library"
DEEPSTORE = "deepstore"


@dataclass(frozen=True)
class AvailabilitySlot:
    start: str
    end: str

    @property
    def date(self) -> str:
        """The opening's date at the venue, so it compares with the venue's today."""
        start = datetime.fromisoformat(self.start)
        return start.astimezone(VENUE_TIME_ZONE).date().isoformat()

    def to_json(self) -> dict[str, str]:
        return {"from": self.start, "to": self.end}


# Venue name, lowercased, to its next opening times in order.
OpeningTimes = dict[str, list[AvailabilitySlot]]


@dataclass(frozen=True)
class FolioItemState:
    status: str | None
    suppressed: bool
    location_code: str | None
    location_name: str | None
    # The location's library, which decides whether it is deepstore.
    library_name: str | None
    held: bool


@dataclass(frozen=True)
class Items:
    # Every item on the work, physical and digital, as the catalogue API returns them.
    catalogue_items: list[dict[str, Any]]
    # Keyed by FOLIO item UUID.
    folio_states: dict[str, FolioItemState]


@dataclass(frozen=True)
class Availability:
    items: Items
    opening_times: OpeningTimes
