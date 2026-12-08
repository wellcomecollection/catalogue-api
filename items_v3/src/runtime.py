"""Service wiring: the FOLIO, catalogue API and content API clients.

FOLIO has three tenants, prod, test and dev, and a request picks one with
``folioTenant`` (prod by default). Each tenant's settings are SSM parameters under
``FOLIO_SSM_PREFIX``: ``<tenant>/okapi_url``, ``<tenant>/okapi_tenant`` and the
SecureString ``<tenant>/okapi_credentials``, holding
``{"username": ..., "password": ...}``. They are read at runtime, the first time
a container uses the tenant. The catalogue API is ``CATALOGUE_API_URL``, with
``CATALOGUE_API_ELASTIC_CLUSTER`` naming its preview cluster until cutover. The
content API, for venue opening times, is ``CONTENT_API_URL``.
"""

import json
import os
from functools import cache
from typing import Any

from clients.catalogue_api import CatalogueApiClient
from clients.content_api import ContentApiClient
from folio_client import FolioClient

FOLIO_TENANTS = ("prod", "test", "dev")
DEFAULT_FOLIO_TENANT = "prod"
FOLIO_SETTINGS = ("okapi_url", "okapi_tenant", "okapi_credentials")

# One deadline for the whole request, under the Lambda's 10 and the gateway's 29
# (README, Timeouts). Provisional: measured calls take about 100 ms.
REQUEST_BUDGET_SECONDS = 5.0
# Per call, so a hung one leaves time for a retry, or for the other calls.
FOLIO_TIMEOUT_SECONDS = 2.0
CATALOGUE_API_TIMEOUT_SECONDS = 2.0
CONTENT_API_TIMEOUT_SECONDS = 2.0


def _ssm_client() -> Any:
    import boto3
    from botocore.config import Config

    # Seconds, as the request has, not boto's default minute. with_retry doesn't
    # know boto's errors, so boto retries once itself.
    config = Config(
        connect_timeout=2,
        read_timeout=2,
        retries={"mode": "standard", "total_max_attempts": 2},
    )
    return boto3.client("ssm", config=config)


def folio_settings(tenant: str, ssm: Any = None) -> dict[str, str]:
    """The tenant's settings by name, in one SSM call."""
    prefix = os.environ["FOLIO_SSM_PREFIX"].rstrip("/")
    names = {f"{prefix}/{tenant}/{setting}": setting for setting in FOLIO_SETTINGS}
    response = (ssm or _ssm_client()).get_parameters(
        Names=list(names), WithDecryption=True
    )
    if response["InvalidParameters"]:
        raise KeyError(f"FOLIO settings missing: {response['InvalidParameters']}")
    return {names[p["Name"]]: p["Value"] for p in response["Parameters"]}


@cache
def folio_client(tenant: str) -> FolioClient:
    """One client per tenant per container, so its token survives warm invocations."""
    settings = folio_settings(tenant)
    credentials = json.loads(settings["okapi_credentials"])
    return FolioClient(
        base_url=settings["okapi_url"],
        tenant=settings["okapi_tenant"],
        username=credentials["username"],
        password=credentials["password"],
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
