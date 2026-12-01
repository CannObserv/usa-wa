"""Resource ids and the capture cycle for caucus Committee-on-Committees documents (#647).

Pure strings and dates, shared by the raw harvest and (later) the role build's staging model,
which must read the archive without importing the transport.

**One revision, one resource.** A caucus revises its proposal up to the week before day one,
sometimes under a new filename (SDC's 2025 "January changes") and sometimes, presumably, in
place. Each revision is kept as its own dated resource and never merged, so the id carries the
digest:

    coc:<biennium>:<first-seen date>:<sha256[:12]>:<document path>

New bytes at an old URL therefore mint a new id and can never overwrite the old one. The
**document path** is the URL's path, and an Internet Archive copy's path is its original's.
So the same bytes reached on-site, through the Archive or from an operator's file are
recognised as one revision rather than archived three times.

**The first-seen date** is the day our archive first held the bytes: the fetch date, an
Archive copy's capture date, or the date an operator states for a file they hand over. It is
evidence of *when the proposal stood*, which is what the proposed (``-elect``) stage needs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import urlsplit

#: ``fetch``-style resource-id prefix for a caucus document revision.
COC_RESOURCE_PREFIX = "coc:"

_SHA12 = re.compile(r"^[0-9a-f]{12}$")
_BIENNIUM = re.compile(r"^\d{4}-\d{2}$")

#: An Internet Archive snapshot path: ``/web/<timestamp>[<modifier>_]/<original URL>``.
_IA_SNAPSHOT = re.compile(r"^/web/\d{1,14}(?:[a-z]{2}_)?/(?P<original>.+)$")
_IA_HOSTS = {"web.archive.org", "web-beta.archive.org"}


@dataclass(frozen=True)
class CocResource:
    """A parsed ``coc:`` resource id."""

    biennium: str
    seen_on: date
    sha12: str
    document: str


def document_path(url: str) -> str:
    """The document a URL names, independent of the route that reached it.

    The path without its leading or trailing ``/``, plus ``?query`` when the path alone is
    empty (a ``?p=`` shortlink). An Internet Archive snapshot URL yields its original's path.
    Raises ``ValueError`` for an address that names no document.
    """
    parts = urlsplit(url.strip())
    if parts.hostname in _IA_HOSTS:
        snapshot = _IA_SNAPSHOT.match(parts.path)
        if snapshot:
            original = snapshot["original"]
            if parts.query:
                original = f"{original}?{parts.query}"
            return document_path(original)
    path = parts.path.strip("/")
    if not path and parts.query:
        return f"?{parts.query}"
    if not path:
        raise ValueError(f"{url!r} names no document")
    return path


def coc_resource_id(biennium: str, seen_on: date, sha256: str, document: str) -> str:
    """The archive resource id for one revision of one caucus document."""
    sha12 = sha256[:12].lower()
    if not _SHA12.match(sha12):
        raise ValueError(f"not a sha256 digest: {sha256!r}")
    if not _BIENNIUM.match(biennium):
        raise ValueError(f"not a biennium label: {biennium!r}")
    return f"{COC_RESOURCE_PREFIX}{biennium}:{seen_on.isoformat()}:{sha12}:{document}"


def parse_coc_resource_id(resource_id: str) -> CocResource:
    """Recover the parts of a ``coc:`` resource id. The document may itself contain ``:``."""
    if not resource_id.startswith(COC_RESOURCE_PREFIX):
        raise ValueError(f"unknown resource_id: {resource_id!r}")
    parts = resource_id[len(COC_RESOURCE_PREFIX) :].split(":", 3)
    if len(parts) != 4:
        raise ValueError(f"malformed resource_id: {resource_id!r}")
    biennium, seen_on, sha12, document = parts
    if not _BIENNIUM.match(biennium) or not _SHA12.match(sha12) or not document:
        raise ValueError(f"malformed resource_id: {resource_id!r}")
    try:
        seen = date.fromisoformat(seen_on)
    except ValueError as exc:
        raise ValueError(f"malformed resource_id: {resource_id!r}") from exc
    return CocResource(biennium=biennium, seen_on=seen, sha12=sha12, document=document)


@dataclass(frozen=True)
class CaptureCycle:
    """One biennium's proposal season: from ``opens`` through the session's first day.

    Documents published inside the window belong to the cycle, and the re-check runs only
    while :meth:`recheck_open`. It is dated on purpose. Past day one, the job reports the
    cycle closed rather than going quiet, so the timer is retired, or the next cycle declared,
    by a person rather than forgotten.
    """

    biennium: str
    opens: date
    day_one: date

    def __post_init__(self) -> None:
        if self.opens > self.day_one:
            raise ValueError(f"{self.biennium}: opens {self.opens} after day one {self.day_one}")

    def in_window(self, day: date) -> bool:
        """``day`` falls in ``[opens, day_one]``."""
        return self.opens <= day <= self.day_one

    def recheck_open(self, today: date) -> bool:
        """The re-check still has work: today is on or before day one."""
        return today <= self.day_one

    def months(self) -> list[tuple[int, int]]:
        """Every ``(year, month)`` the window touches — the WordPress upload folders a
        document of this cycle can sit in."""
        months: list[tuple[int, int]] = []
        day = self.opens.replace(day=1)
        while day <= self.day_one:
            months.append((day.year, day.month))
            day = (day + timedelta(days=32)).replace(day=1)
        return months


#: The 2027-28 cycle. The window opens 2026-11-01: every proposal the #643 audit dated
#: falls between 2022-11-30 and 2025-01-08, after the November general election. Day one is
#: the session's first day, 2027-01-11 (RCW 44.04.010, the second Monday in January).
CYCLE_2027_28 = CaptureCycle("2027-28", opens=date(2026, 11, 1), day_one=date(2027, 1, 11))

#: The cycle the re-check serves. Rolling it to 2029-30 is a deliberate code change.
CURRENT_CYCLE = CYCLE_2027_28
