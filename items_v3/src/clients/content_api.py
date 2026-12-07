"""Reads venue opening times from the content API, as the v2 items service does."""

import json
import logging
import urllib.parse
import urllib.request

from models import DEEPSTORE, LIBRARY, AvailabilitySlot, OpeningTimes

logger = logging.getLogger(__name__)


class ContentApiClient:
    def __init__(self, base_url: str, *, timeout: float = 30):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def opening_times(self) -> OpeningTimes:
        """The library's and deepstore's next opening times, keyed by lowercased
        venue title. Both are always fetched: one call costs the same as two, and
        which one an item needs isn't known until FOLIO answers."""
        query = urllib.parse.urlencode({"title": f"{LIBRARY},{DEEPSTORE}"})
        req = urllib.request.Request(
            f"{self.base_url}/venues?{query}", headers={"accept": "application/json"}
        )
        logger.info("Content API GET /venues")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            body = json.loads(resp.read().decode())
        return {
            venue["title"].lower(): [
                AvailabilitySlot(start=t["open"], end=t["close"])
                for t in venue.get("nextOpeningDates", [])
            ]
            for venue in body.get("results", [])
        }
