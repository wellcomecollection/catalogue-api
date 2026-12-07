"""The data the service fetches and computes, shared by the clients, the fetch and
the rules so none of them imports another for a type."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from folio_inventory.locations import ResolvedLocation
from folio_inventory.models import FolioEnrichedItem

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
    # Parsed by the shared folio_inventory package, as the pipeline parses it.
    item: FolioEnrichedItem
    # Typed as the pipeline types it, bound-with included; None when it has no type.
    location: ResolvedLocation | None
    # Another reader has an open request on it.
    held: bool


@dataclass(frozen=True)
class Items:
    # Every item on the work, physical and digital, as the catalogue API returns them.
    catalogue_items: list[dict[str, Any]]
    # Keyed by FOLIO item UUID. None when FOLIO couldn't be read, so every item
    # is as indexed and the response is degraded.
    folio_states: dict[str, FolioItemState] | None


@dataclass(frozen=True)
class Availability:
    items: Items
    # None when the content API couldn't be read, so no item gets dates.
    opening_times: OpeningTimes | None
