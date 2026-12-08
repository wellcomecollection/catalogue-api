"""The request's time budget, and one retry of a transient upstream failure inside it
(platform#6656)."""

import time
import urllib.error
from collections.abc import Callable
from concurrent.futures import Future

import structlog

from folio_client import FolioError

logger = structlog.get_logger(__name__)

# A retry with less time left than this couldn't finish before the response is built.
MIN_RETRY_SECONDS = 1.0


class Deadline:
    def __init__(self, seconds: float, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._end = clock() + seconds

    def remaining(self) -> float:
        return max(0.0, self._end - self._clock())


def wait[T](future: Future[T], deadline: Deadline) -> T:
    """The future's result, or TimeoutError once the deadline has passed."""
    return future.result(timeout=deadline.remaining())


def is_transient(error: Exception) -> bool:
    """A failure a second attempt might not hit: a 5xx, a timeout or a lost
    connection. A 4xx, or a body we can't read, would fail the same way again."""
    if isinstance(error, urllib.error.HTTPError):
        return error.code >= 500
    if isinstance(error, FolioError):
        return error.status is not None and error.status >= 500
    return isinstance(error, (urllib.error.URLError, TimeoutError, ConnectionError))


def with_retry[T](call: Callable[[], T], deadline: Deadline, upstream: str) -> T:
    """``call()``, again once if it fails transiently and there is time left."""
    try:
        return call()
    except Exception as error:
        if not is_transient(error) or deadline.remaining() < MIN_RETRY_SECONDS:
            raise
        logger.info("Retrying upstream call", upstream=upstream, error=repr(error))
        return call()
