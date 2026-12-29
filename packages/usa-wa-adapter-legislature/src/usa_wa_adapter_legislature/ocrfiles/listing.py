"""The IIS directory-listing parser (#761): entries with their dates, and what each one is.

The file server lists a directory as one ``<pre>`` of lines (audit, findings 2, 3 and 11)::

    10/22/2026  6:22 AM   &lt;dir&gt; <A HREF="…/RCW%20%20%209A%20TITLE/">RCW   9A TITLE</A><br>
     7/12/2024  3:18 PM    8778 <A HREF="….372.htm">RCW  69 . 50 .372.htm</A>

**Numbers, never the spacing.** The directory names are fixed-width and padded: a lettered
title takes the padding's last column (``RCW   9A TITLE`` against ``RCW  15  TITLE``), and a
chapter's parts are right-aligned (``RCW  15 . 04``, ``RCW  15 .140``). So a name is read as
its code, its kind and its parts with every run of whitespace dropped, and a URL is always the
href the listing gave, never one rebuilt from a cite.

**What each listing holds:**

- **A code's root** (``RCW/``): one directory per title, plus directories that aren't titles
  (``Images/``), which are dropped.
- **A title's listing** (``RCW  15  TITLE/``): the title's digest directory (``RCW  15   TITLE``,
  the same title number), and one directory per chapter.
- **A chapter's listing** (#762): its digest file, one file per section, and the article markers
  (``.100999`` …), which are **not** sections and are dropped.

The listing's times carry no zone; they are kept as printed (``YYYY-MM-DDTHH:MM``) and used
only to detect change, never published (spec § Known limits). :func:`listed_at` reads one as UTC.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit

from usa_wa_adapter_legislature.ocrfiles.resources import (
    HOST,
    is_chapter,
    is_section,
    is_title,
    within,
)
from usa_wa_common.legislative_calendar import SITE_TZ

KIND_TITLE = "TITLE"
KIND_CHAPTER = "CHAPTER"

_LABELS = ("RCW", "WAC")


class UnreadableListing(ValueError):
    """A wire that isn't an IIS directory listing of the file server."""


@dataclass(frozen=True)
class ListingEntry:
    """One line of a listing."""

    name: str
    href: str
    modified: str
    size: int | None
    is_dir: bool


@dataclass(frozen=True)
class DirName:
    """A directory name, read: ``RCW  15 .140  CHAPTER`` → (``RCW``, ``CHAPTER``, ``15.140``)."""

    label: str
    kind: str
    number: str


@dataclass(frozen=True)
class TitleContents:
    """A title's listing, read: its digest directory, its chapters, and what was neither."""

    digest: ListingEntry | None
    chapters: tuple[tuple[str, ListingEntry], ...]
    ignored: tuple[str, ...]


@dataclass(frozen=True)
class ChapterContents:
    """A chapter's listing, read: its section files, and the entries that were nothing known."""

    sections: tuple[tuple[str, ListingEntry], ...]
    unread: tuple[str, ...]


_PRE = re.compile(r"<pre>(.*?)</pre>", re.IGNORECASE | re.DOTALL)
_LINE = re.compile(
    r"(?P<month>\d{1,2})/(?P<day>\d{1,2})/(?P<year>\d{4})\s+"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2})\s*(?P<ampm>AM|PM)\s+"
    r"(?P<size>&lt;dir&gt;|<dir>|\d+)\s+"
    r"<A\s+HREF=\"(?P<href>[^\"]+)\"\s*>(?P<name>[^<]*)</A>",
    re.IGNORECASE,
)
_PARENT = re.compile(r"\[To Parent Directory\]", re.IGNORECASE)
_DIR_NAME = re.compile(r"^\s*(RCW|WAC)\s+(.+?)\s*(TITLE|CHAPTER)\s*$")
_FILE_NAME = re.compile(r"^\s*(RCW|WAC)\s+(.+?)\s*\.htm\s*$", re.IGNORECASE)
_SPACE = re.compile(r"\s+")
#: An article marker: an article's number followed by ``999`` (``.100999``, ``.499999``), and in
#: some WAC chapters a word (``-009999 SUBCAPTION``). No section of either code is numbered so.
_ARTICLE_MARKER = re.compile(r"^\d{3}999(?:[A-Z]{2,})?$")


def _modified(match: re.Match[str]) -> str:
    hour = int(match["hour"]) % 12 + (12 if match["ampm"].upper() == "PM" else 0)
    stamp = datetime(
        int(match["year"]), int(match["month"]), int(match["day"]), hour, int(match["minute"])
    )
    return stamp.strftime("%Y-%m-%dT%H:%M")


def parse_listing(wire: bytes, url: str) -> list[ListingEntry]:
    """Every entry of the listing at ``url``, in the order listed.

    :class:`UnreadableListing` for a page that isn't a listing (no ``<pre>`` holding the
    parent link or an entry), or one whose href leaves the file server. An empty directory is
    a listing with no entries.
    """
    text = wire.decode("utf-8", errors="replace")
    pre = _PRE.search(text)
    if pre is None:
        raise UnreadableListing(f"{url}: no <pre> listing")
    body = pre.group(1)
    matches = list(_LINE.finditer(body))
    if not matches and not _PARENT.search(body):
        raise UnreadableListing(f"{url}: neither a parent link nor an entry")
    entries = []
    for match in matches:
        href = urljoin(url, html.unescape(match["href"]))
        parts = urlsplit(href)
        if parts.hostname != HOST:
            raise UnreadableListing(f"{url}: an entry's href leaves the file server: {href}")
        size = match["size"]
        is_dir = not size.isdigit()
        entries.append(
            ListingEntry(
                name=html.unescape(match["name"]),
                href=parts._replace(scheme="https").geturl(),
                modified=_modified(match),
                size=None if is_dir else int(size),
                is_dir=is_dir,
            )
        )
    return entries


def _number(raw: str) -> str:
    return _SPACE.sub("", raw)


def read_dir_name(name: str) -> DirName | None:
    """A title or chapter directory's code, kind and number; ``None`` for anything else, a
    number of the wrong shape for its kind included."""
    match = _DIR_NAME.match(name)
    if match is None:
        return None
    label, raw, kind = match.groups()
    number = _number(raw)
    code = label.lower()
    ok = is_title(number) if kind == KIND_TITLE else is_chapter(code, number)
    return DirName(label, kind, number) if ok else None


def root_titles(entries: list[ListingEntry], label: str) -> list[tuple[str, ListingEntry]]:
    """A code root's titles, ``(title, entry)`` in listed order; anything else is dropped. Two
    names that read as one number are one title: the first stands (PR B review)."""
    titles: dict[str, ListingEntry] = {}
    for entry in entries:
        read = read_dir_name(entry.name) if entry.is_dir else None
        if read is not None and read.label == label and read.kind == KIND_TITLE:
            titles.setdefault(read.number, entry)
    return list(titles.items())


def title_contents(entries: list[ListingEntry], label: str, title: str) -> TitleContents:
    """A title's digest directory (the one directory with the title's own number) and its
    chapter directories, ``(chapter, entry)`` in listed order. Every other entry is named in
    ``ignored``, never adopted, a second name for a chapter already listed included (PR B
    review: the first stands)."""
    digest: ListingEntry | None = None
    chapters: dict[str, ListingEntry] = {}
    ignored: list[str] = []
    for entry in entries:
        read = read_dir_name(entry.name) if entry.is_dir else None
        if read is None or read.label != label:
            ignored.append(entry.name)
        elif read.kind == KIND_TITLE and read.number == title and digest is None:
            digest = entry
        elif (
            read.kind == KIND_CHAPTER and within(title, read.number) and read.number not in chapters
        ):
            chapters[read.number] = entry
        else:
            ignored.append(entry.name)
    return TitleContents(digest=digest, chapters=tuple(chapters.items()), ignored=tuple(ignored))


def chapter_contents(entries: list[ListingEntry], label: str, chapter: str) -> ChapterContents:
    """A chapter's section files, ``(cite, entry)`` in listed order (#762). The chapter's own
    digest and the article markers are not sections. Every other entry is named in ``unread``: a
    name that doesn't read, another chapter's, or a second file for a section already listed (the
    first stands). A file nobody asks for is text lost, so it is said."""
    code = label.lower()
    sections: dict[str, ListingEntry] = {}
    unread: list[str] = []
    for entry in entries:
        match = None if entry.is_dir else _FILE_NAME.match(entry.name)
        if match is None or match[1] != label:
            unread.append(entry.name)
            continue
        cite = _number(match[2])
        if cite == f"{chapter}{KIND_CHAPTER.upper()}":
            continue
        if _ARTICLE_MARKER.match(re.split(r"[.-]", cite)[-1]):
            continue
        if not is_section(code, cite) or not within(chapter, cite) or cite in sections:
            unread.append(entry.name)
            continue
        sections[cite] = entry
    return ChapterContents(sections=tuple(sections.items()), unread=tuple(unread))


def listed_at(modified: str, fetched_at: str) -> datetime:
    """When a listed file changed, in UTC, from the time printed (:attr:`ListingEntry.modified`)
    and when the listing was fetched.

    The server prints every time at the UTC offset in force **when it is asked**, whatever the
    file's own day was: a December listing gives a July change an hour early (#762's audit; no
    directory of 5,648 held then reads older than the digest in it, against 3,400 read as civil
    time). Compared as printed, every date would seem to move when the clocks change."""
    offset = datetime.fromisoformat(fetched_at).astimezone(SITE_TZ).utcoffset()
    return (datetime.fromisoformat(modified) - offset).replace(tzinfo=UTC)


def digest_url(entry: ListingEntry) -> str:
    """The digest file inside a title or chapter directory: the directory's href, then its own
    last path segment with ``.htm`` (all four digest fixtures)."""
    if not entry.is_dir:
        raise ValueError(f"not a directory: {entry.name!r}")
    base = entry.href.rstrip("/")
    return f"{base}/{base.rsplit('/', 1)[-1]}.htm"
