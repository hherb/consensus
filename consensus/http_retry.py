"""A GET that retries a transient fault briefly (issue #190).

For a request a user is waiting on, such as a provider's model list. The
caller keeps its own client and gets the response or the exception back
unchanged, so its error wording does not change. `AIClient._post_with_retry`
is shaped for completions and `http_fetch.fetch_capped` for URL ingestion
(its own client, a size cap, `FetchError`); this shares the latter's
definition of a transient status and its ``Retry-After`` parsing.
"""

import asyncio
import logging
from datetime import datetime, timezone
from time import monotonic

import httpx

from .http_fetch import is_retryable_status, redact_url, retry_after_seconds

logger = logging.getLogger(__name__)

#: Attempts per request, the first included.
GET_MAX_RETRIES = 3

#: Seconds before the first retry; doubled for each later one.
GET_RETRY_BASE_DELAY = 0.5

#: Seconds, counted from the first attempt, by which the last retry must have
#: started. It bounds the waiting, not an attempt: the client's timeout does.
GET_RETRY_BUDGET = 10.0


def retry_wait(attempt: int, elapsed: float,
               retry_after: float | None = None) -> float | None:
    """How long to wait before the next attempt, or ``None`` to give up.

    Args:
        attempt: How many retries were already made (0 after the first try).
        elapsed: Seconds since the first attempt started.
        retry_after: The server's ``Retry-After`` in seconds, if it sent one.

    Returns:
        The wait in seconds: our backoff, or the server's when that is
        longer. ``None`` when no attempt is left, or when the wait would end
        after ``GET_RETRY_BUDGET``.
    """
    if attempt >= GET_MAX_RETRIES - 1:
        return None
    wait = max(GET_RETRY_BASE_DELAY * 2 ** attempt, retry_after or 0.0)
    return wait if elapsed + wait <= GET_RETRY_BUDGET else None


async def get_with_retry(client: httpx.AsyncClient, url: str) -> httpx.Response:
    """GET *url*, trying again after a transient fault (golden rule 5).

    Timeouts, connection failures and the statuses `is_retryable_status`
    names are retried with exponential backoff, as far as `retry_wait`
    allows. Anything else is final at once.

    Args:
        client: The caller's client; its headers, timeout and transport apply.
        url: The URL to fetch.

    Returns:
        The final response, whatever its status: the caller checks it.

    Raises:
        httpx.TimeoutException, httpx.ConnectError: No retry was left.
    """
    started = monotonic()
    attempt = 0
    while True:
        try:
            response = await client.get(url)
        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            wait = retry_wait(attempt, monotonic() - started)
            if wait is None:
                raise
            fault = type(exc).__name__
        else:
            if not is_retryable_status(response.status_code):
                return response
            wait = retry_wait(
                attempt, monotonic() - started,
                retry_after_seconds(response.headers.get("retry-after"),
                                    datetime.now(timezone.utc)))
            if wait is None:
                return response
            fault = f"HTTP {response.status_code}"
        attempt += 1
        logger.warning(
            "GET %s failed (%s); retry %d of %d in %.1fs",
            redact_url(url), fault, attempt, GET_MAX_RETRIES - 1, wait)
        await asyncio.sleep(wait)
