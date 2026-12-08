"""Service wiring: the FOLIO and catalogue API clients, built from the environment.

FOLIO follows the identity API's v2 settings (``OKAPI_URL``, ``OKAPI_TENANT``,
``OKAPI_SECRET_PARAM``), where the parameter is a SecureString holding
``{"username": ..., "password": ...}``. The catalogue API is ``CATALOGUE_API_URL``,
with ``CATALOGUE_API_ELASTIC_CLUSTER`` naming its preview cluster until cutover.
The content API, for venue opening times, is ``CONTENT_API_URL``.
"""

import json
import os
from collections.abc import Callable
from functools import cache
from typing import Any

from clients.catalogue_api import CatalogueApiClient
from clients.content_api import ContentApiClient
from folio_client import FolioClient
from folio_client.client import CredentialsProvider

# One deadline for the whole request, under the Lambda's 10 and the gateway's 29
# (README, Timeouts). Provisional: measured calls take about 100 ms.
REQUEST_BUDGET_SECONDS = 5.0
# Per call, so a hung one leaves time for a retry, or for the other calls.
FOLIO_TIMEOUT_SECONDS = 2.0
CATALOGUE_API_TIMEOUT_SECONDS = 2.0
CONTENT_API_TIMEOUT_SECONDS = 2.0


def ssm_credentials(
    param_name: str, ssm_client: Callable[[], Any] | None = None
) -> CredentialsProvider:
    """A credentials provider that reads the service account from SSM.

    FolioClient keeps what it returns, so SSM is read once per container.
    """

    def provide() -> tuple[str, str]:
        if ssm_client is None:
            import boto3

            client = boto3.client("ssm")
        else:
            client = ssm_client()
        value = client.get_parameter(Name=param_name, WithDecryption=True)
        creds = json.loads(value["Parameter"]["Value"])
        return creds["username"], creds["password"]

    return provide


@cache
def folio_client() -> FolioClient:
    """One client per container, so its token survives warm invocations."""
    return FolioClient(
        base_url=os.environ["OKAPI_URL"],
        tenant=os.environ["OKAPI_TENANT"],
        credentials_provider=ssm_credentials(os.environ["OKAPI_SECRET_PARAM"]),
        timeout=FOLIO_TIMEOUT_SECONDS,
    )


@cache
def catalogue_api_client() -> CatalogueApiClient:
    return CatalogueApiClient(
        base_url=os.environ["CATALOGUE_API_URL"],
        elastic_cluster=os.environ.get("CATALOGUE_API_ELASTIC_CLUSTER") or None,
        timeout=CATALOGUE_API_TIMEOUT_SECONDS,
    )


@cache
def content_api_client() -> ContentApiClient:
    return ContentApiClient(
        base_url=os.environ["CONTENT_API_URL"], timeout=CONTENT_API_TIMEOUT_SECONDS
    )
