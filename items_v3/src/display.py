"""Access conditions in the catalogue API's display shape.

The ids and labels copy the pipeline ingestor's (``ingestor/models/display/
access_method.py`` and ``access_status.py``), so an updated condition matches an
indexed one. They apply to every source, so they aren't in the folio_inventory package.
"""

from typing import Any

from folio_inventory.access_rules import AccessResult

ACCESS_METHODS = {
    "OnlineRequest": ("online-request", "Online request"),
    "ManualRequest": ("manual-request", "Manual request"),
    "NotRequestable": ("not-requestable", "Not requestable"),
    "ViewOnline": ("view-online", "View online"),
    "OpenShelves": ("open-shelves", "Open shelves"),
}

ACCESS_STATUSES = {
    "Open": ("open", "Open"),
    "OpenWithAdvisory": ("open-with-advisory", "Open with advisory"),
    "Restricted": ("restricted", "Restricted"),
    "Safeguarded": ("safeguarded", "Safeguarded"),
    "ByAppointment": ("by-appointment", "By appointment"),
    "TemporarilyUnavailable": ("temporarily-unavailable", "Temporarily unavailable"),
    "Unavailable": ("unavailable", "Unavailable"),
    "Closed": ("closed", "Closed"),
    "LicensedResources": ("licensed-resources", "Licensed resources"),
    "PermissionRequired": ("permission-required", "Permission required"),
}


def _id_label(pair: tuple[str, str], display_type: str) -> dict[str, str]:
    return {"id": pair[0], "label": pair[1], "type": display_type}


def access_condition(result: AccessResult) -> dict[str, Any]:
    """As the index holds it: an absent status or note is left out, not null."""
    condition: dict[str, Any] = {
        "method": _id_label(ACCESS_METHODS[result.method], "AccessMethod")
    }
    if result.status:
        condition["status"] = _id_label(ACCESS_STATUSES[result.status], "AccessStatus")
    if result.note:
        condition["note"] = result.note
    condition["type"] = "AccessCondition"
    return condition
