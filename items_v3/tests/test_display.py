"""Updated access conditions in the shape the index holds them."""

import pytest
from folio_inventory.access_rules import AccessResult, rules

from display import ACCESS_METHODS, ACCESS_STATUSES, access_condition


@pytest.mark.parametrize("rule", rules(), ids=lambda r: r["rule_id"])
def test_every_method_and_status_the_table_gives_has_an_id_and_label(
    rule: dict[str, str],
) -> None:
    # Fails on a pin bump that adds a value the copied mappings don't have.
    assert rule["method"] in ACCESS_METHODS
    assert not rule["status"] or rule["status"] in ACCESS_STATUSES


def test_a_condition_matches_the_indexed_shape() -> None:
    # As the catalogue API returned item v9m3ewes on 2026-12-03.
    assert access_condition(AccessResult("OnlineRequest", "Open", None)) == {
        "method": {
            "id": "online-request",
            "type": "AccessMethod",
            "label": "Online request",
        },
        "status": {"id": "open", "type": "AccessStatus", "label": "Open"},
        "type": "AccessCondition",
    }


def test_a_missing_status_and_note_are_left_out() -> None:
    # As item kjvkk3vx, which has a note and no status.
    assert access_condition(
        AccessResult("NotRequestable", None, "Please request top item.")
    ) == {
        "method": {
            "id": "not-requestable",
            "type": "AccessMethod",
            "label": "Not requestable",
        },
        "note": "Please request top item.",
        "type": "AccessCondition",
    }
