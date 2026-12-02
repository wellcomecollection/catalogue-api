"""Venue opening times from the content API."""

from conftest import FakeContentApi

from clients.content_api import ContentApiClient
from models import DEEPSTORE, LIBRARY, AvailabilitySlot


def opening(day: str) -> dict[str, str]:
    return {"open": f"{day}T10:00:00.000Z", "close": f"{day}T17:00:00.000Z"}


def test_fetches_library_and_deepstore_in_one_call(content_api: FakeContentApi) -> None:
    # As the live API answers: titled venues, in no particular order.
    content_api.body = {
        "type": "ResultList",
        "results": [
            {
                "type": "Venue",
                "id": "d",
                "title": "Deepstore",
                "nextOpeningDates": [opening("2026-12-01")],
            },
            {
                "type": "Venue",
                "id": "l",
                "title": "Library",
                "nextOpeningDates": [opening("2026-12-02")],
            },
        ],
    }

    opening_times = ContentApiClient(content_api.url + "/content/v0/").opening_times()

    assert opening_times == {
        DEEPSTORE: [
            AvailabilitySlot("2026-12-01T10:00:00.000Z", "2026-12-01T17:00:00.000Z")
        ],
        LIBRARY: [
            AvailabilitySlot("2026-12-02T10:00:00.000Z", "2026-12-02T17:00:00.000Z")
        ],
    }
    assert content_api.requests == [
        ("/content/v0/venues", {"title": ["library,deepstore"]})
    ]


def test_a_venue_without_opening_dates_has_none(content_api: FakeContentApi) -> None:
    content_api.body = {"results": [{"title": "Library"}]}

    assert ContentApiClient(content_api.url).opening_times() == {LIBRARY: []}
