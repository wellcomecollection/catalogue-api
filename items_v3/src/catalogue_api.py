"""Reads a work and its items from the catalogue API, as the v2 items service does."""

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)

# 404 is an unknown work, 410 a deleted one and 302 a work merged into another.
_NOT_VISIBLE = {302, 404, 410}


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    # A merged work redirects to its target; following it would serve the target's
    # items under the merged work's id.
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class CatalogueApiClient:
    def __init__(
        self, base_url: str, *, elastic_cluster: str | None = None, timeout: int = 30
    ):
        self.base_url = base_url.rstrip("/")
        # The catalogue API's preview cluster, until FOLIO works are its default.
        self.elastic_cluster = elastic_cluster
        self.timeout = timeout
        self._opener = urllib.request.build_opener(_NoRedirects)

    def visible_work(self, work_id: str) -> dict[str, Any] | None:
        """The work with its identifiers and items, or None if it isn't visible."""
        params = {"include": "identifiers,items"}
        if self.elastic_cluster:
            params["elasticCluster"] = self.elastic_cluster
        path = f"/works/{urllib.parse.quote(work_id, safe='')}"
        req = urllib.request.Request(
            f"{self.base_url}{path}?{urllib.parse.urlencode(params)}",
            headers={"accept": "application/json"},
        )
        logger.info("Catalogue API GET %s", path)
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                work: dict[str, Any] = json.loads(resp.read().decode())
                return work
        except urllib.error.HTTPError as e:
            if e.code in _NOT_VISIBLE:
                return None
            raise
