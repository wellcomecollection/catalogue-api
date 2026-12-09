"""FOLIO's per-tenant settings from SSM, and the per-container clients."""

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from structlog.testing import capture_logs

import runtime
from folio_client import FolioClient, FolioError

PREFIX = "/items/folio"


class FakeSsm:
    """SSM's GetParameters over a dict of parameters."""

    def __init__(self, parameters: dict[str, str]):
        self.parameters = parameters
        self.requests: list[dict[str, Any]] = []

    def get_parameters(self, **kwargs: Any) -> dict[str, Any]:
        self.requests.append(kwargs)
        names = kwargs["Names"]
        return {
            "Parameters": [
                {"Name": n, "Value": self.parameters[n]}
                for n in names
                if n in self.parameters
            ],
            "InvalidParameters": [n for n in names if n not in self.parameters],
        }


def tenant_parameters(tenant: str) -> dict[str, str]:
    return {
        f"{PREFIX}/{tenant}/okapi_url": f"https://okapi-{tenant}.test.invalid/",
        f"{PREFIX}/{tenant}/okapi_tenant": f"fs-{tenant}",
        f"{PREFIX}/{tenant}/okapi_credentials": json.dumps(
            {"username": f"svc-{tenant}", "password": "secret"}
        ),
    }


@pytest.fixture
def ssm(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSsm]:
    fake = FakeSsm({**tenant_parameters("prod"), **tenant_parameters("test")})
    monkeypatch.setenv("FOLIO_SSM_PREFIX", PREFIX + "/")
    monkeypatch.setattr(runtime, "_ssm_client", lambda: fake)
    runtime._folio_clients.clear()
    yield fake
    runtime._folio_clients.clear()


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=fake))
    return fake


def login_fails(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    def login(self: FolioClient) -> str:
        raise FolioError(f"OKAPI login failed ({status})", status)

    monkeypatch.setattr(FolioClient, "login", login)


def test_a_tenant_s_settings_are_read_in_one_decrypted_call(ssm: FakeSsm) -> None:
    settings = runtime.folio_settings("test")

    assert settings["okapi_tenant"] == "fs-test"
    assert ssm.requests == [
        {
            "Names": [
                f"{PREFIX}/test/okapi_url",
                f"{PREFIX}/test/okapi_tenant",
                f"{PREFIX}/test/okapi_credentials",
            ],
            "WithDecryption": True,
        }
    ]


def test_a_tenant_without_settings_raises(ssm: FakeSsm) -> None:
    # fetch_availability degrades on it, as on any FOLIO failure.
    with pytest.raises(KeyError, match="dev/okapi_url"):
        runtime.folio_client("dev")


def test_folio_client_is_one_per_tenant_per_container(ssm: FakeSsm) -> None:
    prod = runtime.folio_client("prod")
    test = runtime.folio_client("test")

    assert runtime.folio_client("prod") is prod
    assert len(ssm.requests) == 2
    assert (prod.base_url, prod.tenant) == (
        "https://okapi-prod.test.invalid",
        "fs-prod",
    )
    assert (test.base_url, test.tenant) == (
        "https://okapi-test.test.invalid",
        "fs-test",
    )
    assert test.timeout == runtime.FOLIO_TIMEOUT_SECONDS


def test_settings_are_reread_once_old_and_an_unchanged_client_is_kept(
    ssm: FakeSsm, clock: Clock
) -> None:
    prod = runtime.folio_client("prod")
    clock.now += runtime.FOLIO_SETTINGS_MAX_AGE_SECONDS - 1
    assert runtime.folio_client("prod") is prod
    assert len(ssm.requests) == 1

    clock.now += 1
    # Same settings: the same client, so its token is kept.
    assert runtime.folio_client("prod") is prod
    assert len(ssm.requests) == 2


def test_changed_settings_take_effect_once_reread(ssm: FakeSsm, clock: Clock) -> None:
    prod = runtime.folio_client("prod")
    ssm.parameters[f"{PREFIX}/prod/okapi_tenant"] = "fs-moved"

    assert runtime.folio_client("prod") is prod
    clock.now += runtime.FOLIO_SETTINGS_MAX_AGE_SECONDS
    assert runtime.folio_client("prod").tenant == "fs-moved"


@pytest.mark.parametrize("status", [401, 422])
def test_a_rejected_login_rereads_the_settings_for_the_next_request(
    ssm: FakeSsm, clock: Clock, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    prod = runtime.folio_client("prod")
    login_fails(monkeypatch, status)
    with pytest.raises(FolioError):
        prod.login()

    # Well within the max age, and the same settings: a new client anyway.
    replacement = runtime.folio_client("prod")
    assert replacement is not prod
    assert len(ssm.requests) == 2
    assert runtime.folio_client("prod") is replacement


def test_folio_s_own_failure_to_log_in_keeps_the_settings(
    ssm: FakeSsm, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    prod = runtime.folio_client("prod")
    login_fails(monkeypatch, 503)
    with pytest.raises(FolioError):
        prod.login()

    assert runtime.folio_client("prod") is prod
    assert len(ssm.requests) == 1


def test_a_failed_reread_keeps_a_working_client(
    ssm: FakeSsm, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    prod = runtime.folio_client("prod")
    ssm.parameters.clear()
    clock.now += runtime.FOLIO_SETTINGS_MAX_AGE_SECONDS

    with capture_logs() as logs:
        assert runtime.folio_client("prod") is prod
    assert [e["event"] for e in logs] == ["FOLIO settings not reread"]
    # Not marked as read, so the next request tries SSM again.
    runtime.folio_client("prod")
    assert len(ssm.requests) == 3


def test_a_failed_reread_after_a_rejected_login_raises(
    ssm: FakeSsm, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    prod = runtime.folio_client("prod")
    login_fails(monkeypatch, 401)
    with pytest.raises(FolioError):
        prod.login()
    ssm.parameters.clear()

    # The old client is known not to work, so the request degrades.
    with pytest.raises(KeyError):
        runtime.folio_client("prod")


def test_catalogue_api_client_is_one_per_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CATALOGUE_API_URL", "https://api.test.invalid/catalogue/v2/")
    monkeypatch.setenv("CATALOGUE_API_ELASTIC_CLUSTER", "folio-testing")
    runtime.catalogue_api_client.cache_clear()

    client = runtime.catalogue_api_client()

    assert runtime.catalogue_api_client() is client
    assert client.base_url == "https://api.test.invalid/catalogue/v2"
    assert client.elastic_cluster == "folio-testing"
    runtime.catalogue_api_client.cache_clear()


def test_an_empty_cluster_setting_means_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CATALOGUE_API_URL", "https://api.test.invalid/catalogue/v2")
    monkeypatch.setenv("CATALOGUE_API_ELASTIC_CLUSTER", "")
    runtime.catalogue_api_client.cache_clear()

    assert runtime.catalogue_api_client().elastic_cluster is None
    runtime.catalogue_api_client.cache_clear()


def test_content_api_client_is_one_per_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "CONTENT_API_URL", "https://content.api.test.invalid/content/v0/"
    )
    runtime.content_api_client.cache_clear()

    client = runtime.content_api_client()

    assert runtime.content_api_client() is client
    assert client.base_url == "https://content.api.test.invalid/content/v0"
    runtime.content_api_client.cache_clear()
