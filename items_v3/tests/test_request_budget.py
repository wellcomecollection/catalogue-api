"""The request deadline and the retry inside it."""

import urllib.error
from typing import Any

import pytest

from folio_client import FolioError
from request_budget import MIN_RETRY_SECONDS, Deadline, is_transient, with_retry


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://upstream", code, "", {}, None)  # type: ignore[arg-type]


def test_the_deadline_counts_down_to_zero() -> None:
    clock = Clock()
    deadline = Deadline(5, clock)

    clock.now += 2
    assert deadline.remaining() == 3
    clock.now += 10
    assert deadline.remaining() == 0


@pytest.mark.parametrize(
    ("error", "transient"),
    [
        (http_error(503), True),
        (http_error(404), False),
        (FolioError("down", 502), True),
        (FolioError("bad query", 422), False),
        (FolioError("No Folio credentials configured"), False),
        (urllib.error.URLError("connection refused"), True),
        (TimeoutError("timed out"), True),
        (ValueError("unreadable body"), False),
    ],
)
def test_which_failures_are_transient(error: Exception, transient: bool) -> None:
    assert is_transient(error) is transient


class Flaky:
    def __init__(self, *outcomes: Any) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0

    def __call__(self) -> Any:
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_a_transient_failure_is_retried_once() -> None:
    call = Flaky(http_error(503), http_error(503), "never reached")

    with pytest.raises(urllib.error.HTTPError):
        with_retry(call, Deadline(5), "upstream")
    assert call.calls == 2


def test_no_retry_without_time_for_one() -> None:
    clock = Clock()
    deadline = Deadline(5, clock)
    clock.now += 5 - MIN_RETRY_SECONDS / 2
    call = Flaky(http_error(503), "ok")

    with pytest.raises(urllib.error.HTTPError):
        with_retry(call, deadline, "upstream")
    assert call.calls == 1
