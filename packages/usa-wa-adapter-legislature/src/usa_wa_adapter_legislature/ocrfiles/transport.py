"""Transport for the OCR file server (#761): ``lawfilesext.leg.wa.gov``, conditional GETs.

Every request to the host goes through one :class:`OcrFilesClient` and waits on one limiter,
:func:`ocrfiles_limiter`. **#748 imports both** for its bill and amendment text, so the host has
one limiter, never two (spec § For #748). Four rules bind it:

- **At most one request a second** (the owner's ceiling). The knob
  ``USA_WA_OCRFILES_MIN_REQUEST_INTERVAL`` defaults to 1.0 s, and any value below a second is
  clamped to it, from the environment or from ``--pause-seconds``. Only the test suite's
  autouse fixture goes below, through ``configure_ocrfiles_rate_limit(…, below_floor=True)``.
  The limiter is in-process, so the ``ocrfiles`` units and #748's run on different schedules.
- **A generic** ``User-Agent``, the caucus transport's (#643's privacy lesson).
- **https only, and no redirect followed.** ``http://`` is rewritten before sending, since each
  ``http`` hop costs a 301 (#748's measurement). Every URL fetched is one of two entry points or
  an href the server's own listing gave, so a 3xx is unexpected: it raises like any non-2xx. A
  URL on any other host is refused before a request, ``app.leg.wa.gov`` above all.
- **Conditional where the server sends validators.** The publish-info files and the digests
  carry an ``ETag`` and a ``Last-Modified``; the directory listings carry neither (audit; brief
  review, 2026-12-22). Given either, the GET is conditional, and a 304 comes back as
  :data:`FETCHED_NOT_MODIFIED` with no body.

**Transient failures are retried** (the caucus transport's pattern): 429/502/503/504 and
timeouts, after :data:`DEFAULT_BACKOFF`. Every attempt waits on the limiter. Anything else
raises ``httpx.HTTPStatusError`` at once.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from types import TracebackType

import httpx

from usa_wa_adapter_legislature.caucus.transport import GENERIC_USER_AGENT
from usa_wa_adapter_legislature.ocrfiles.resources import https_url
from usa_wa_adapter_legislature.ratelimit import RateLimiter, env_float

#: The owner's ceiling: one request a second to this host. Nothing but the test seam goes below.
MIN_REQUEST_INTERVAL_FLOOR = 1.0

DEFAULT_OCRFILES_MIN_REQUEST_INTERVAL = 1.0

OCRFILES_MIN_INTERVAL_ENV = "USA_WA_OCRFILES_MIN_REQUEST_INTERVAL"

#: Per-request httpx timeout (each connect and each read). The largest P1 wire recorded is the
#: 69.50 digest, 102 KB in 0.08 s.
#: Seconds per attempt, whole: httpx's own timeout bounds each connect and read, so a body
#: trickled a byte a minute would never end; the attempt's total deadline is this too (review
#: round 5).
DEFAULT_TIMEOUT = 60.0

#: Waits before the second and third attempts of a transiently failed GET.
DEFAULT_BACKOFF: tuple[float, ...] = (30.0, 90.0)

_TRANSIENT_STATUSES = frozenset({429, 502, 503, 504})

#: A 200: the body is :attr:`OcrFetched.wire`.
FETCHED_OK = "ok"
#: A 304 to a conditional GET: the body held is still current.
FETCHED_NOT_MODIFIED = "not-modified"

_backoff: list[tuple[float, ...]] = [DEFAULT_BACKOFF]


def _clamp(min_interval: float) -> float:
    return max(MIN_REQUEST_INTERVAL_FLOOR, min_interval)


def env_min_interval() -> float:
    """``USA_WA_OCRFILES_MIN_REQUEST_INTERVAL``, clamped to the floor (default on unset or
    malformed)."""
    return _clamp(env_float(OCRFILES_MIN_INTERVAL_ENV, DEFAULT_OCRFILES_MIN_REQUEST_INTERVAL))


_OCRFILES_LIMITER = RateLimiter(env_min_interval())


def ocrfiles_limiter() -> RateLimiter:
    """The ``lawfilesext.leg.wa.gov`` limiter, for every client on this host (#748's included).
    Read at call time, so a test that swaps :data:`_OCRFILES_LIMITER` swaps it for them too."""
    return _OCRFILES_LIMITER


def configure_ocrfiles_rate_limit(min_interval: float, *, below_floor: bool = False) -> None:
    """Set the host's min-interval (seconds), clamped to :data:`MIN_REQUEST_INTERVAL_FLOOR`.
    ``below_floor`` is the test suite's seam, and nothing else's."""
    _OCRFILES_LIMITER.set_interval(min_interval if below_floor else _clamp(min_interval))


def configure_ocrfiles_backoff(backoff: tuple[float, ...]) -> None:
    """Set the retry waits every later :class:`OcrFilesClient` defaults to; ``()`` retries
    nothing (the test suite's autouse fixture)."""
    _backoff[0] = tuple(backoff)


class RequestLimitReached(Exception):
    """The client's request limit is spent: the request was not sent."""


@dataclass(frozen=True)
class OcrFetched:
    """One answer: a body (``ok``), or word that the held body is current (``not-modified``)."""

    status: str
    wire: bytes | None
    url: str
    content_type: str | None
    etag: str | None
    last_modified: str | None

    @property
    def validators(self) -> dict[str, str]:
        """The response's validators, as a manifest entry's ``extra`` records them."""
        found = {"etag": self.etag, "last_modified": self.last_modified}
        return {k: v for k, v in found.items() if v is not None}


class OcrFilesClient:
    """An async GET client for one run. Use as ``async with OcrFilesClient() as client``."""

    def __init__(
        self,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        backoff: tuple[float, ...] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        limit: int | None = None,
    ) -> None:
        self._timeout = timeout
        #: Requests this client may send, retries included; the one past it raises
        #: :class:`RequestLimitReached` instead of going out (review round 5).
        self.limit = limit
        self._backoff = backoff if backoff is not None else _backoff[0]
        self._sleep = sleep
        self._client: httpx.AsyncClient | None = None
        #: Requests sent through this client, retries included: what a run's cap counts.
        self.requests = 0

    async def __aenter__(self) -> OcrFilesClient:
        self._client = httpx.AsyncClient(
            timeout=self._timeout,
            follow_redirects=False,
            headers={"user-agent": GENERIC_USER_AGENT},
            event_hooks={"request": [self._gate]},
        )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def get(
        self, url: str, *, etag: str | None = None, last_modified: str | None = None
    ) -> OcrFetched:
        """GET ``url`` (made https), conditionally when a validator is given. A 304 is
        :data:`FETCHED_NOT_MODIFIED`; any other non-2xx raises, after the retries a transient
        failure gets. ``ValueError``, before any request, for a URL off the file server."""
        if self._client is None:
            raise RuntimeError("OcrFilesClient.get outside `async with`")
        url = https_url(url)
        headers = {}
        if etag is not None:
            headers["if-none-match"] = etag
        if last_modified is not None:
            headers["if-modified-since"] = last_modified
        response = await self._get_with_retries(self._client, url, headers)
        common = {
            "url": str(response.request.url),
            "content_type": response.headers.get("content-type"),
            "etag": response.headers.get("etag"),
            "last_modified": response.headers.get("last-modified"),
        }
        if response.status_code == 304:
            return OcrFetched(status=FETCHED_NOT_MODIFIED, wire=None, **common)
        response.raise_for_status()
        return OcrFetched(status=FETCHED_OK, wire=response.content, **common)

    async def _get_with_retries(
        self, client: httpx.AsyncClient, url: str, headers: dict[str, str]
    ) -> httpx.Response:
        for wait in (*self._backoff, None):
            # The limit and the courtesy wait come first, outside the deadline: a wait sends
            # nothing, and counts nothing (review round 6).
            if self.limit is not None and self.requests >= self.limit:
                raise RequestLimitReached(f"{self.limit} requests sent")
            await asyncio.to_thread(ocrfiles_limiter().acquire)
            try:
                async with asyncio.timeout(self._timeout):
                    response = await client.get(url, headers=headers)
            except TimeoutError as exc:
                if wait is None:
                    raise httpx.ReadTimeout(f"no whole answer within {self._timeout:g} s") from exc
            except httpx.TimeoutException:
                if wait is None:
                    raise
            else:
                if response.status_code not in _TRANSIENT_STATUSES or wait is None:
                    return response
            await self._sleep(wait)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _gate(self, _request: httpx.Request) -> None:
        """Request hook: count the send. The host limiter was waited on before it, in a
        worker thread (:meth:`~usa_wa_adapter_legislature.ratelimit.RateLimiter.acquire`
        sleeps with ``time.sleep``), and :attr:`limit` checked."""
        self.requests += 1
