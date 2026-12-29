"""Transport for the caucus sources (#647): plain GETs, a generic agent, one limiter per host.

Every request of a run goes through one :class:`CaucusClient`. That covers the media
listing, each feed page, each CDX query, each document and every redirect hop. Two rules
bind it:

- **A generic** ``User-Agent`` (:data:`GENERIC_USER_AGENT`) that names neither this project
  nor a person (#643's privacy lesson, ``docs/COMMANDS.md``). It doesn't pose as a browser
  either. Two caucus sites refuse automated clients, and the answer to that is the Internet
  Archive or an operator's file, never a disguise.
- **A courtesy gate per host** (the #77/#236 pattern). A run touches up to four hosts, the two
  caucus sites it reads directly plus ``web.archive.org``, so each gets its own
  :class:`~usa_wa_adapter_legislature.ratelimit.RateLimiter`. One shared knob,
  ``USA_WA_CAUCUS_MIN_REQUEST_INTERVAL`` (default 1.5 s), spaces requests to the same host.
  The gate is an httpx request hook, so redirect hops are spaced too. It is in-process, and a
  fresh run's first request never waits.

**Transient failures are retried** (CR 9). 429/502/503/504 and timeouts are retried after
:data:`DEFAULT_BACKOFF` (a ``Retry-After`` wins, up to :data:`MAX_RETRY_AFTER`). Anything
else, a 403 above all, is a lasting answer and is never retried.

**The Internet Archive is asked less** (#708). Its CDX answers 503 when it sheds load and
504 when a prefix query outruns its 60 s gateway. In the first nine days of the 2027-28
capture (2026-12-01 to 12-09), 51 of 101 CDX requests failed, 43 of them with a 503 in about
five seconds. A first try answered 52% of queries, a second 22% more and a third 12% more:
each retry rescued about half of what reached it. Two rules follow:

- **One retry, a minute later** (:data:`ARCHIVE_BACKOFF`), against two for the caucus sites.
  The second retry's rescues aren't worth a third request to a service that has already
  said it is busy twice. A missed day costs little, because the Archive keeps its captures
  and the harvest asks again tomorrow; the job alerts only once a folder has gone days
  without a good read (:mod:`~usa_wa_adapter_legislature.caucus.archive_turns`, #816).
- **Busy once, busy for the run.** When an Archive request ends busy (a transient status
  after its retry, or a timeout), the client sends the Archive nothing more until it is
  closed: every later Archive request raises :class:`ArchiveBusy` without being sent. A
  lasting answer (a 403, a 404) is not busy and stops nothing.

Every non-200 answer from the Archive is logged (``caucus_archive_response``) with its
status, its ``Retry-After``, its headers (cookies excepted) and how long it took, and a
timeout with how long it waited (``caucus_archive_timeout``). Whether a 503 is aimed at this
client or at everyone shows only there.

Otherwise status handling is the caller's: a non-2xx raises ``httpx.HTTPStatusError``, except
a 404 the caller asked to see (``missing_ok``, the end of a paged feed).
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from types import TracebackType
from typing import Any

import httpx

from clearinghouse_core.logging import get_logger
from usa_wa_adapter_legislature.ratelimit import RateLimiter, env_float

logger = get_logger(__name__)

#: Names no project, no person, no contact address, and no browser.
GENERIC_USER_AGENT = "archival-fetcher/1.0"

#: Courtesy floor between two requests to one host. A run is a handful of requests per host
#: (one media listing, ~10 feed pages, one CDX query, the documents), so 1.5 s costs seconds.
DEFAULT_CAUCUS_MIN_REQUEST_INTERVAL = 1.5

CAUCUS_MIN_INTERVAL_ENV = "USA_WA_CAUCUS_MIN_REQUEST_INTERVAL"

#: Per-request httpx timeout (each connect and each read). A month's CDX query took up to
#: 51 s live, and the Archive's gateway answers 504 at 60 s, so waiting longer buys nothing.
DEFAULT_TIMEOUT = 75.0

#: Waits before the second and third attempts of a transiently failed GET.
DEFAULT_BACKOFF: tuple[float, ...] = (30.0, 90.0)

#: The longest ``Retry-After`` honoured; a longer one waits this long.
MAX_RETRY_AFTER = 120.0

_TRANSIENT_STATUSES = frozenset({429, 502, 503, 504})

#: The request extension :meth:`CaucusClient._gate` stamps with the send time (CR 4).
_SENT_AT = "usa_wa_sent_at"

#: The Internet Archive's hosts: asked under the rules of #708 (the module docstring).
ARCHIVE_HOSTS = frozenset({"web.archive.org", "web-beta.archive.org"})

#: The wait before the Archive's one retry. A ``Retry-After`` wins, up to
#: :data:`MAX_RETRY_AFTER`.
ARCHIVE_BACKOFF: tuple[float, ...] = (60.0,)

#: The backoff a client built without one uses: :data:`DEFAULT_BACKOFF`, unless the test
#: suite's autouse fixture has set ``()`` through :func:`configure_caucus_backoff`.
_backoff: list[tuple[float, ...]] = [DEFAULT_BACKOFF]
_archive_backoff: list[tuple[float, ...]] = [ARCHIVE_BACKOFF]


def configure_caucus_backoff(
    backoff: tuple[float, ...], *, archive_backoff: tuple[float, ...] | None = None
) -> None:
    """Set the retry waits every later :class:`CaucusClient` defaults to; ``()`` retries
    nothing. ``archive_backoff`` defaults to ``backoff``, so ``()`` silences both."""
    _backoff[0] = tuple(backoff)
    _archive_backoff[0] = tuple(backoff if archive_backoff is None else archive_backoff)


class ArchiveBusy(httpx.HTTPError):
    """An Archive request not sent: the Archive answered busy earlier in this run (#708)."""


def is_transient(exc: BaseException) -> bool:
    """Whether ``exc`` is weather (a busy status, a timeout, a request skipped as busy)
    rather than a lasting answer."""
    if isinstance(exc, ArchiveBusy | httpx.TimeoutException):
        return True
    return (
        isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in _TRANSIENT_STATUSES
    )


def _env_min_interval() -> float:
    """Read ``USA_WA_CAUCUS_MIN_REQUEST_INTERVAL`` (default on unset/malformed)."""
    return env_float(CAUCUS_MIN_INTERVAL_ENV, DEFAULT_CAUCUS_MIN_REQUEST_INTERVAL)


class HostLimiters:
    """A :class:`RateLimiter` per host, made on first use, all at one interval."""

    def __init__(
        self,
        min_interval: float,
        *,
        factory: Callable[[float], RateLimiter] = RateLimiter,
    ) -> None:
        self._interval = min_interval
        self._factory = factory
        self._by_host: dict[str, RateLimiter] = {}
        self._lock = threading.Lock()

    def set_interval(self, min_interval: float) -> None:
        """Change the interval for every host, present and future."""
        with self._lock:
            self._interval = min_interval
            for limiter in self._by_host.values():
                limiter.set_interval(min_interval)

    def acquire(self, host: str) -> None:
        """Block until ``host``'s next slot."""
        with self._lock:
            limiter = self._by_host.get(host)
            if limiter is None:
                limiter = self._by_host[host] = self._factory(self._interval)
        limiter.acquire()


#: The limiters every caucus run shares.
_CAUCUS_LIMITERS = HostLimiters(_env_min_interval())


def configure_caucus_rate_limit(min_interval: float) -> None:
    """Set the per-host min-interval (seconds). Maps ``--pause-seconds`` onto the limiters.
    The test suite zeroes it via an autouse fixture."""
    _CAUCUS_LIMITERS.set_interval(min_interval)


@dataclass(frozen=True)
class Fetched:
    """One response body as fetched, with what the archive records about it."""

    wire: bytes
    url: str
    content_type: str | None
    headers: Mapping[str, str]

    @property
    def sha256(self) -> str:
        """The body's digest, the archive's object key."""
        return hashlib.sha256(self.wire).hexdigest()

    @property
    def text(self) -> str:
        """The body as text (UTF-8, undecodable bytes replaced): for index pages only."""
        return self.wire.decode("utf-8", errors="replace")


class CaucusClient:
    """An async GET client for one run. Use as ``async with CaucusClient() as client``."""

    def __init__(
        self,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        limiters: HostLimiters | None = None,
        backoff: tuple[float, ...] | None = None,
        archive_backoff: tuple[float, ...] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._timeout = timeout
        self._limiters = limiters if limiters is not None else _CAUCUS_LIMITERS
        self._backoff = backoff if backoff is not None else _backoff[0]
        self._archive_backoff = (
            archive_backoff if archive_backoff is not None else _archive_backoff[0]
        )
        self._sleep = sleep
        self._client: httpx.AsyncClient | None = None
        #: Why the Archive is asked nothing more this run (#708), once it has answered busy.
        self._archive_busy: str | None = None

    async def __aenter__(self) -> CaucusClient:
        self._client = httpx.AsyncClient(
            timeout=self._timeout,
            follow_redirects=True,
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
        self, url: str, *, params: Any = None, missing_ok: bool = False
    ) -> Fetched | None:
        """GET ``url``. ``None`` for a 404 when ``missing_ok``; any other non-2xx raises,
        after the retries a transient failure gets. Raises :class:`ArchiveBusy`, sending
        nothing, for an Archive URL once the Archive has answered busy this run."""
        if self._client is None:
            raise RuntimeError("CaucusClient.get outside `async with`")
        archive = httpx.URL(url).host in ARCHIVE_HOSTS
        if archive and self._archive_busy is not None:
            raise ArchiveBusy(
                f"not asked: the Archive answered busy earlier this run ({self._archive_busy})"
            )
        response = await self._get_with_retries(self._client, url, params, archive=archive)
        if missing_ok and response.status_code == 404:
            return None
        response.raise_for_status()
        return Fetched(
            wire=response.content,
            url=str(response.request.url),
            content_type=response.headers.get("content-type"),
            headers=dict(response.headers),
        )

    async def _get_with_retries(
        self, client: httpx.AsyncClient, url: str, params: Any, *, archive: bool
    ) -> httpx.Response:
        backoff = self._archive_backoff if archive else self._backoff
        for attempt, wait in enumerate((*backoff, None), start=1):
            started = time.monotonic()
            try:
                response = await client.get(url, params=params)
            except httpx.TimeoutException as exc:
                if archive:
                    _log_archive_timeout(url, attempt, started, exc)
                if wait is None:
                    if archive:
                        self._mark_archive_busy(type(exc).__name__, url)
                    raise
            else:
                if archive and response.status_code != 200:
                    _log_archive_response(response, attempt)
                transient = response.status_code in _TRANSIENT_STATUSES
                if not transient or wait is None:
                    if archive and transient:
                        self._mark_archive_busy(str(response.status_code), url)
                    return response
                wait = _retry_after(response, default=wait)
            await self._sleep(wait)
        raise AssertionError("unreachable")  # pragma: no cover

    def _mark_archive_busy(self, status: str, url: str) -> None:
        self._archive_busy = status
        logger.warning("caucus_archive_busy", extra={"status": status, "url": url})

    async def _gate(self, request: httpx.Request) -> None:
        """Request hook: wait on the request's host limiter, in a worker thread so the
        event loop isn't stalled by ``time.sleep``."""
        await asyncio.to_thread(self._limiters.acquire, request.url.host)
        # When the request leaves, after our own spacing: a timeout's wait is measured from
        # here, as ``response.elapsed`` is (CR 4).
        request.extensions[_SENT_AT] = time.monotonic()


def _log_archive_response(response: httpx.Response, attempt: int) -> None:
    """One non-200 Archive answer, with what tells rate-limiting from overload (#708)."""
    logger.warning(
        "caucus_archive_response",
        extra={
            "url": str(response.request.url),
            "status": response.status_code,
            "attempt": attempt,
            "retry_after": response.headers.get("retry-after"),
            "elapsed_ms": int(response.elapsed.total_seconds() * 1000),
            "headers": {
                name: value
                for name, value in response.headers.items()
                if "cookie" not in name.lower()
            },
        },
    )


def _log_archive_timeout(
    url: str, attempt: int, started: float, exc: httpx.TimeoutException
) -> None:
    """One Archive timeout, with how long the Archive kept us waiting (#708): from the
    request's send (:meth:`CaucusClient._gate`), else from ``started``."""
    try:
        started = exc.request.extensions.get(_SENT_AT, started)
    except RuntimeError:  # an exception raised with no request attached
        pass
    logger.warning(
        "caucus_archive_timeout",
        extra={
            "url": url,
            "attempt": attempt,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "detail": type(exc).__name__,
        },
    )


def _retry_after(response: httpx.Response, *, default: float) -> float:
    """The response's ``Retry-After`` in seconds (capped), else ``default``. The HTTP-date
    form reads as ``default``: rare, and a date in the past or far future helps no one."""
    try:
        seconds = float(response.headers.get("retry-after", ""))
    except ValueError:
        return default
    return min(max(seconds, 0.0), MAX_RETRY_AFTER)
