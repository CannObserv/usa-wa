"""Transport for the directories and day-one journals (#648): plain GETs on ``leg.wa.gov``.

Two rules bind it:

- **The roster's host limiter, not a second one** (#236). Every request waits on
  :func:`~usa_wa_adapter_legislature.roster_pdf.transport.leg_limiter`, knob
  ``USA_WA_LEG_MIN_REQUEST_INTERVAL``, through an httpx request hook, so redirect hops are
  spaced too. It is in-process: it keeps one run at one rate, and the units keep two runs
  apart by running on different days.
- **A generic** ``User-Agent``, the caucus transport's (#643's privacy lesson): no project,
  no person, no contact address, and no browser.

**No validators to be conditional on.** ``leg.wa.gov/media`` sends neither ``ETag`` nor
``Last-Modified`` (measured 2026-12-01 on GET and HEAD, as #237 found for the roster). The
change signal is the href: each re-issue mints a new media key. So the harvest fetches only
hrefs it hasn't recorded, and the transport stays a plain GET. Every response is still
checked for one (#695, owner: "check for ETAG"): a validator the site starts sending is logged
``leg_documents_validator_seen``, so the nightly journal capture re-measures #648's finding at
no extra request, and a conditional GET can be built on evidence, not hope.

No retries: the re-check is monthly, and a failed document is contained, reported, and fetched
by the next run, since an href never recorded is fetched again. A non-2xx raises
``httpx.HTTPStatusError``.
"""

from __future__ import annotations

import asyncio
from types import TracebackType

import httpx

from clearinghouse_core.logging import get_logger
from usa_wa_adapter_legislature.caucus.transport import GENERIC_USER_AGENT, Fetched
from usa_wa_adapter_legislature.roster_pdf.transport import leg_limiter

logger = get_logger(__name__)

#: Per-request httpx timeout (each connect and each read), the roster's: the largest edition
#: is 7.5 MB (2017).
DEFAULT_TIMEOUT = 120.0


class LegDocumentsClient:
    """An async GET client for one run. Use as ``async with LegDocumentsClient() as client``."""

    def __init__(self, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        self._timeout = timeout
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> LegDocumentsClient:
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

    async def get(self, url: str) -> Fetched:
        """GET ``url``; any non-2xx raises."""
        if self._client is None:
            raise RuntimeError("LegDocumentsClient.get outside `async with`")
        response = await self._client.get(url)
        response.raise_for_status()
        _note_validators(url, response.headers)
        return Fetched(
            wire=response.content,
            url=str(response.request.url),
            content_type=response.headers.get("content-type"),
            headers=dict(response.headers),
        )


def _note_validators(url: str, headers: httpx.Headers) -> None:
    """Log a response's ``ETag``/``Last-Modified``, if the site ever sends one (#695)."""
    etag, last_modified = headers.get("etag"), headers.get("last-modified")
    if etag is not None or last_modified is not None:
        logger.info(
            "leg_documents_validator_seen",
            extra={"url": url, "etag": etag, "last_modified": last_modified},
        )


async def _gate(request: httpx.Request) -> None:
    """Request hook: wait on the host limiter in a worker thread, since
    :meth:`~usa_wa_adapter_legislature.ratelimit.RateLimiter.acquire` sleeps with
    ``time.sleep`` and would otherwise stall the event loop."""
    await asyncio.to_thread(leg_limiter().acquire)
