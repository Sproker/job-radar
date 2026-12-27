import random
import time
from typing import Protocol

import httpx
from loguru import logger
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from job_radar.config import RequestConfig

RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


class FetchError(Exception):
    """A page could not be fetched. status_code is set for HTTP-level failures."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class RetryableFetchError(FetchError):
    """A failure that is worth another attempt."""


class Fetcher(Protocol):
    """All the rest of the program needs: the HTML for a URL."""

    def get(self, url: str) -> str: ...

    def close(self) -> None: ...


class HttpFetcher:
    """Plain HTTP fetcher: one request at a time, with delay, jitter and retries."""

    def __init__(self, config: RequestConfig, headers: dict[str, str]) -> None:
        self._config = config
        self._client = httpx.Client(
            headers=headers,
            timeout=config.timeout_seconds,
            follow_redirects=True,
        )
        self._last_request_at: float | None = None

    def get(self, url: str) -> str:
        retrying = Retrying(
            stop=stop_after_attempt(self._config.retries + 1),
            wait=wait_exponential(multiplier=2, min=2, max=30),
            retry=retry_if_exception_type((httpx.TransportError, RetryableFetchError)),
            before_sleep=_log_retry,
            reraise=True,
        )
        try:
            return retrying(self._request_once, url)
        except (httpx.RequestError, httpx.InvalidURL) as exc:
            raise FetchError(f"request failed for {url}: {exc}") from exc

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "HttpFetcher":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _request_once(self, url: str) -> str:
        self._wait_for_turn()
        logger.debug("GET {}", url)
        response = self._client.get(url)
        self._last_request_at = time.monotonic()

        status = response.status_code
        if status in RETRYABLE_STATUS_CODES:
            raise RetryableFetchError(f"HTTP {status} for {url}", status)
        if status >= 400:
            raise FetchError(f"HTTP {status} for {url}", status)
        return response.text

    def _wait_for_turn(self) -> None:
        """Sleep until the per-site delay (plus random jitter) has passed."""
        if self._last_request_at is None:
            return
        gap = self._config.delay_seconds + random.uniform(0, self._config.jitter_seconds)
        remaining = gap - (time.monotonic() - self._last_request_at)
        if remaining > 0:
            time.sleep(remaining)


def _log_retry(state: RetryCallState) -> None:
    error = state.outcome.exception() if state.outcome else None
    pause = state.next_action.sleep if state.next_action else 0
    logger.warning(
        "Attempt {} failed ({}); retrying in {:.0f}s", state.attempt_number, error, pause
    )
