"""Find each caucus's Committee-on-Committees documents by shape (#647). Pure: no I/O.

Filenames change every cycle (``SDCCommittees2017-1``, ``2025-Cmtes_By-Cmte_Proposal-for-Floor``,
``StandingCommitteeMembership2027``), so nothing here names one (ARCHITECTURE.md: never key a
parser on an exact upstream string). A document belongs to a cycle when it was published
inside the cycle's window **and** has the shape below. Each reader is fed one index a
transport fetched:

- **SDC:** the WordPress media library's JSON (:func:`media_documents`).
- **HDC:** the site's RSS feed, a page at a time (:func:`feed_items`, :func:`hdc_posts`). Since
  2019 they announce each chair in its own press release, not a list. The 2027-28 slate came
  only by email (#704), which an operator hands over; a slate posted on-site matches too.
- **SRC, HRC:** an Internet Archive CDX listing of the caucus's WordPress uploads
  (:func:`cdx_documents`). Both sites refuse automated clients, and we never impersonate a
  browser to get past that.

Anything that is not the index's expected shape raises :class:`UnreadableIndex`. That's the
operator condition "a page we can no longer read", kept apart from "a readable index with
nothing in it", which is a normal answer before a caucus publishes.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import unquote, urlsplit

from usa_wa_adapter_legislature.caucus.resources import CaptureCycle, document_path

#: A committee token: ``committee(s)``, the abbreviation ``cmte(s)``, or ``COC`` (Committee on
#: Committees) as its own token. Matched case-insensitively against a filename or a title.
_COMMITTEE = re.compile(r"committee|cmte|(?<![a-z])coc(?![a-z])", re.IGNORECASE)

#: A chair announcement's title (#647): a ``chair`` word (never the tail of ``wheelchair``)
#: plus a ``committee`` word, or an ``elect`` word in a title that names no ``caucus`` — a
#: caucus officer's election ("elected Vice Chair of the House Democratic Caucus") is not a
#: committee one (#704). Caucus-chair statements, caucus leadership posts and daily e-clips
#: don't match.
_CHAIR = re.compile(r"\bchair", re.IGNORECASE)
#: ``elect``, ``elected``, ``elects`` (and so ``chair-elect``), never ``election`` (CR 4).
_ELECT = re.compile(r"\belect(?:ed|s)?\b", re.IGNORECASE)
_COMMITTEE_WORD = re.compile(r"\bcommittee", re.IGNORECASE)
_CAUCUS = re.compile(r"\bcaucus", re.IGNORECASE)

#: A slate's title (#704): a ``committee`` word plus a ``leadership`` word. The 2027-28 slate,
#: "House Democrats name committee leadership for 2027-28", has no ``chair`` word at all.
_LEADERSHIP = re.compile(r"\bleadership", re.IGNORECASE)

#: A WordPress upload path's month folder: ``.../uploads/<yyyy>/<mm>/<file>``.
_UPLOAD_MONTH = re.compile(r"/(?P<year>\d{4})/(?P<month>\d{2})/[^/]+$")


class UnreadableIndex(ValueError):
    """An index page came back in a shape we can't read. That needs an operator."""


@dataclass(frozen=True)
class Document:
    """A document an index points at, with the date the index says it was published."""

    url: str
    published: date


@dataclass(frozen=True)
class FeedItem:
    """One RSS ``<item>``."""

    title: str
    link: str
    published: datetime


@dataclass(frozen=True)
class ArchivedCopy:
    """One revision of a document as the Internet Archive holds it: its earliest capture."""

    original: str
    timestamp: str
    ia_digest: str

    @property
    def captured_on(self) -> date:
        """The capture's date, the earliest day the Archive held these bytes."""
        return date(int(self.timestamp[:4]), int(self.timestamp[4:6]), int(self.timestamp[6:8]))


def committee_shaped(text: str) -> bool:
    """``text`` (a filename or a title) carries a committee token."""
    return bool(_COMMITTEE.search(unquote(text)))


def chair_post(title: str) -> bool:
    """A press-release title announcing a committee chair, or a slate of them."""
    committee = bool(_COMMITTEE_WORD.search(title))
    if committee and _LEADERSHIP.search(title):
        return True
    if not _CHAIR.search(title):
        return False
    return committee or bool(_ELECT.search(title) and not _CAUCUS.search(title))


def _filename(url: str) -> str:
    return urlsplit(url).path.rsplit("/", 1)[-1]


def media_documents(payload: object, cycle: CaptureCycle) -> list[Document]:
    """The committee-shaped PDFs in one page of a WordPress media-library listing.

    ``payload`` is the decoded JSON of ``/wp-json/wp/v2/media``. Each entry is judged by its
    filename *or* its media title, and dated by ``date_gmt`` (else ``date``).
    """
    if not isinstance(payload, list):
        raise UnreadableIndex(f"media listing is not a list: {type(payload).__name__}")
    found: list[Document] = []
    for entry in payload:
        try:
            url = entry["source_url"]
            stamp = entry.get("date_gmt") or entry["date"]
            published = datetime.fromisoformat(stamp).date()
            title = (entry.get("title") or {}).get("rendered") or ""
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise UnreadableIndex(f"media entry has an unexpected shape: {entry!r}") from exc
        if not isinstance(url, str):
            raise UnreadableIndex(f"media entry source_url is not a string: {entry!r}")
        mime = entry.get("mime_type")
        if mime is not None and mime != "application/pdf":
            continue
        if not cycle.in_window(published):
            continue
        if committee_shaped(_filename(url)) or committee_shaped(html.unescape(title)):
            found.append(Document(url=url, published=published))
    return found


def _text(item: ET.Element, tag: str) -> str:
    node = item.find(tag)
    if node is None or node.text is None:
        raise UnreadableIndex(f"feed item has no <{tag}>")
    return node.text


def feed_items(text: str) -> list[FeedItem]:
    """The items of one RSS 2.0 page. An HTML error page, or an item missing its
    title, link or date, is unreadable.

    Parsed with the stdlib, as the SOS workbook reader does: expat (2.4+) caps entity
    expansion and ElementTree resolves no external entities, and a feed page is bounded
    by the transport's timeout."""
    try:
        root = ET.fromstring(text)  # noqa: S314 — expat entity-hardened; no external entities
    except ET.ParseError as exc:
        raise UnreadableIndex(f"feed is not XML: {exc}") from exc
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise UnreadableIndex(f"feed root is <{root.tag}>, not an RSS channel")
    items: list[FeedItem] = []
    for item in channel.findall("item"):
        try:
            published = parsedate_to_datetime(_text(item, "pubDate")).astimezone(UTC)
        except (TypeError, ValueError) as exc:
            raise UnreadableIndex("feed item has an unreadable <pubDate>") from exc
        title = " ".join(html.unescape(_text(item, "title")).split())
        items.append(FeedItem(title=title, link=_text(item, "link").strip(), published=published))
    return items


def hdc_posts(items: list[FeedItem], cycle: CaptureCycle) -> tuple[list[Document], bool]:
    """The chair announcements on one feed page, and whether the walk can stop.

    The feed runs newest first. The walk has reached the cycle's start once a page holds an
    item older than the window opens, or holds nothing at all, which is the end of the feed.
    """
    matches = [
        Document(url=item.link, published=item.published.date())
        for item in items
        if cycle.in_window(item.published.date()) and chair_post(item.title)
    ]
    reached_start = not items or any(item.published.date() < cycle.opens for item in items)
    return matches, reached_start


def cdx_documents(payload: object, cycle: CaptureCycle) -> list[ArchivedCopy]:
    """The committee-shaped PDF uploads of the cycle in a CDX listing, one per revision.

    ``payload`` is CDX ``output=json``: a header row naming the fields, then one row per
    capture. A revision is a distinct Archive digest of one document (``http`` and ``https``
    originals are one document). Each is represented by its earliest successful capture.
    """
    if not isinstance(payload, list) or not all(isinstance(row, list) for row in payload):
        raise UnreadableIndex(f"CDX listing is not a list of rows: {type(payload).__name__}")
    if not payload:
        return []
    header, *rows = payload
    needed = ("timestamp", "original", "statuscode", "mimetype", "digest")
    if not all(field in header for field in needed):
        raise UnreadableIndex(f"CDX header lacks {needed}: {header!r}")
    at = {field: header.index(field) for field in needed}
    months = set(cycle.months())
    earliest: dict[tuple[str, str], ArchivedCopy] = {}
    for row in rows:
        if len(row) != len(header):
            raise UnreadableIndex(f"CDX row does not match its header: {row!r}")
        original = row[at["original"]]
        if row[at["statuscode"]] != "200" or row[at["mimetype"]] != "application/pdf":
            continue
        month = _UPLOAD_MONTH.search(urlsplit(original).path)
        if not month or (int(month["year"]), int(month["month"])) not in months:
            continue
        if not committee_shaped(_filename(original)):
            continue
        copy = ArchivedCopy(
            original=original, timestamp=row[at["timestamp"]], ia_digest=row[at["digest"]]
        )
        key = (document_path(original), copy.ia_digest)
        if key not in earliest or copy.timestamp < earliest[key].timestamp:
            earliest[key] = copy
    return sorted(earliest.values(), key=lambda c: (document_path(c.original), c.timestamp))


def ia_snapshot_url(copy: ArchivedCopy) -> str:
    """The Archive URL that serves a capture's original bytes (``id_``: no replay banner)."""
    return f"https://web.archive.org/web/{copy.timestamp}id_/{copy.original}"
