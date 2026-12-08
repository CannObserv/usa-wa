"""Transport for the SOS election results archive (#638): the landing page, then the workbook.

The archive is one ``.xlsx`` of every legislative election 1910–2006 (#585 audit). Its path
carries the upload month (``/sites/default/files/2026-04/…``), so a re-upload moves it: the
href is **resolved from the landing page on every run**, as the only anchor whose path ends in
``.xlsx``, and never keyed on the file's name. None or several is
:class:`WorkbookUnlocatable`, an operator condition rather than a guess.

**The repo's first conditional fetch.** Unlike ``leg.wa.gov`` (no validators, #237, #648),
this host sends ``ETag`` and ``Last-Modified``, and answers a request carrying the stored ones
with ``304 Not Modified`` and no body (probed 2026-12-08, recorded under
``docs/research/cassettes/638/``). :meth:`ArchiveClient.fetch_workbook` sends
``If-None-Match`` / ``If-Modified-Since`` when it is given them, and a validator it is not
given is simply not sent: a missing validator makes a full download, never an error.

A courtesy gate spaces every request, redirect hops included (an httpx request hook): its
own :class:`~usa_wa_adapter_sos.ratelimit.AsyncRateLimiter` instance and env knob, one per
upstream host (``www.sos.wa.gov``), ``USA_WA_SOS_SITE_MIN_REQUEST_INTERVAL`` (default 1.0s,
``0`` disables). A generic ``User-Agent`` names no project and no person (#643's lesson; the
caucus transport's value, which this adapter cannot import from a peer). No retries: the
re-check is monthly. A non-2xx other than a 304 raises ``httpx.HTTPStatusError``.
"""

from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser
from types import TracebackType
from urllib.parse import urljoin, urlsplit

import httpx

from usa_wa_adapter_sos.ratelimit import AsyncRateLimiter, env_float

#: The archive's landing page on the SOS site. The workbook's href is resolved from it on
#: every run, never stored as a constant: its path carries the upload month (``2026-04``),
#: so a re-upload moves it (#585).
ARCHIVE_LANDING_URL = (
    "https://www.sos.wa.gov/elections/data-research/election-data-and-maps/"
    "election-results-and-voters-pamphlets/washington-state-election-results-archive"
)

#: Names no project, no person, no contact address, and no browser.
GENERIC_USER_AGENT = "archival-fetcher/1.0"

#: Env knob for the ``www.sos.wa.gov`` courtesy floor (seconds).
SITE_MIN_INTERVAL_ENV = "USA_WA_SOS_SITE_MIN_REQUEST_INTERVAL"

#: Default floor between two requests to the SOS site: a run is two or three requests.
DEFAULT_SITE_MIN_REQUEST_INTERVAL = 1.0

#: Per-request timeout (each connect and each read). The workbook is ~2.5 MB.
DEFAULT_TIMEOUT = 120.0

_SITE_LIMITER = AsyncRateLimiter(
    env_float(SITE_MIN_INTERVAL_ENV, DEFAULT_SITE_MIN_REQUEST_INTERVAL)
)


def configure_site_rate_limit(min_interval: float) -> None:
    """Set the ``www.sos.wa.gov`` min-interval (seconds); the tests zero it."""
    _SITE_LIMITER.set_interval(min_interval)


class WorkbookUnlocatable(LookupError):
    """The landing page links no workbook, or several: which one is the archive is the
    operator's call, never a guess."""

    def __init__(self, hrefs: tuple[str, ...]) -> None:
        self.hrefs = hrefs
        super().__init__(f"expected one .xlsx href on the landing page, found {len(hrefs)}")


class _Anchors(HTMLParser):
    """Collects every ``<a href>``, in page order."""

    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)


def workbook_hrefs(html: str) -> list[str]:
    """Every distinct anchor href whose path ends in ``.xlsx`` (any case), in page order."""
    anchors = _Anchors()
    anchors.feed(html)
    found = [h for h in anchors.hrefs if urlsplit(h).path.lower().endswith(".xlsx")]
    return list(dict.fromkeys(found))


@dataclass(frozen=True)
class WorkbookFetch:
    """One workbook request's answer. ``wire`` is ``None`` on a 304; ``etag`` and
    ``last_modified`` are the response's validators (a 304 repeats them)."""

    url: str
    status: int
    wire: bytes | None
    content_type: str | None
    etag: str | None
    last_modified: str | None

    @property
    def not_modified(self) -> bool:
        """The server answered the stored validators with ``304``: nothing changed."""
        return self.status == httpx.codes.NOT_MODIFIED


class ArchiveClient:
    """An async client for one run. Use as ``async with ArchiveClient() as client``."""

    def __init__(
        self, *, landing_url: str = ARCHIVE_LANDING_URL, timeout: float = DEFAULT_TIMEOUT
    ) -> None:
        self._landing_url = landing_url
        self._timeout = timeout
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> ArchiveClient:
        self._client = httpx.AsyncClient(
            timeout=self._timeout,
            follow_redirects=True,
            headers={"user-agent": GENERIC_USER_AGENT},
            event_hooks={"request": [_gate]},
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

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("ArchiveClient used outside `async with`")
        return self._client

    @staticmethod
    def choose_href(hrefs: list[str]) -> str:
        """The one workbook href, or :class:`WorkbookUnlocatable`."""
        if len(hrefs) != 1:
            raise WorkbookUnlocatable(tuple(hrefs))
        return hrefs[0]

    async def resolve_workbook_url(self) -> str:
        """GET the landing page; the absolute URL of its one workbook link."""
        response = await self._http().get(self._landing_url)
        response.raise_for_status()
        href = self.choose_href(workbook_hrefs(response.text))
        return urljoin(str(response.url), href)

    async def fetch_workbook(
        self, url: str, *, etag: str | None = None, last_modified: str | None = None
    ) -> WorkbookFetch:
        """GET the workbook, conditional on whichever validators are given."""
        headers = {}
        if etag:
            headers["if-none-match"] = etag
        if last_modified:
            headers["if-modified-since"] = last_modified
        response = await self._http().get(url, headers=headers)
        not_modified = response.status_code == httpx.codes.NOT_MODIFIED
        if not not_modified:
            response.raise_for_status()
        return WorkbookFetch(
            url=str(response.url),
            status=response.status_code,
            wire=None if not_modified else response.content,
            content_type=response.headers.get("content-type"),
            etag=response.headers.get("etag"),
            last_modified=response.headers.get("last-modified"),
        )


async def _gate(request: httpx.Request) -> None:
    """Request hook: every request, redirect hops included, waits on the site's gate."""
    await _SITE_LIMITER.acquire()
