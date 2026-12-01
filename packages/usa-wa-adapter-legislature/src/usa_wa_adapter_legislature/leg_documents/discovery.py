"""Find the directories and the day-one journals on ``leg.wa.gov`` by shape (#648). Pure.

Every document sits at a CMS media key, ``/media/<key>/<file>.pdf``, minted per upload, so no
URL is ever hard-coded and none is keyed on link text (ARCHITECTURE.md). Three readers, each fed
one page a transport fetched:

- :func:`directory_documents`: the legislator-directories page. A **directory** is a media
  file whose name starts with a year and carries ``directory``, never ``pictorial``. The word
  ``telephone`` can't be the key: two editions misspell it (``1937-telphone-…``,
  ``1977-79-1977-tellephone-…``). The pictorial directories on the same page are filed as
  ``68th-session-2023.pdf`` and carry neither.
- :func:`journal_year_pages`: a chamber's daily-journal page, which links one page per year
  (``…/senate-daily-journals/2025/``). Found as a child of the chamber page's own path.
- :func:`day_one_journals`: a year page. **Day one** is ``[hs]j_<yy>_001.pdf`` for that year.

A page in a shape we can't read raises :class:`UnreadableIndex`: an operator condition, kept
apart from a readable page that has nothing yet (2027's year page before its first journal).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from usa_wa_adapter_legislature.leg_documents.coverage import DIRECTORY, JOURNAL
from usa_wa_adapter_legislature.leg_documents.resources import document_stem

#: The one host both feeds are served from.
LEG_HOST = "leg.wa.gov"

#: A CMS media file: ``/media/<key>/<file>.pdf``.
_MEDIA_PDF = re.compile(r"^/media/[^/]+/(?P<file>[^/]+\.pdf)$", re.IGNORECASE)

#: A directory edition's file: a leading year, then ``directory`` somewhere in the name.
_DIRECTORY_FILE = re.compile(r"^(?:18|19|20)\d{2}\b.*directory", re.IGNORECASE)
_PICTORIAL = re.compile(r"pictorial", re.IGNORECASE)

#: A daily journal's file: chamber letter, two-digit year, legislative day.
_JOURNAL_FILE = re.compile(r"^(?P<chamber>[hs])j_(?P<yy>\d{2})_(?P<day>\d{3})\.pdf$", re.IGNORECASE)

#: A year page under a chamber page: the chamber's path plus ``<yyyy>/``.
_YEAR_SEGMENT = re.compile(r"^(?P<year>(?:19|20)\d{2})/?$")


class UnreadableIndex(ValueError):
    """An index page came back in a shape we can't read. That needs an operator."""


@dataclass(frozen=True)
class Document:
    """A document an index points at: its absolute URL, its stem, and the link's label."""

    url: str
    stem: str
    label: str = ""


@dataclass(frozen=True)
class _Link:
    href: str
    text: str


#: HTML's void elements: they never close, so they must never count as nesting (CR 11).
_VOID_ELEMENTS = frozenset("area base br col embed hr img input link meta source track wbr".split())


class _Anchors(HTMLParser):
    """Every ``<a href>`` with its own text, the text of nested elements excluded (the size
    ``<span>`` on the directory page, the icon on the journal pages)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[_Link] = []
        self._href: str | None = None
        self._text: list[str] = []
        self._nested = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._close()
            self._href = dict(attrs).get("href")
            self._text, self._nested = [], 0
        elif self._href is not None and tag not in _VOID_ELEMENTS:
            self._nested += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._close()
        elif self._href is not None and self._nested:
            self._nested -= 1

    def handle_data(self, data: str) -> None:
        if self._href is not None and not self._nested:
            self._text.append(data)

    def _close(self) -> None:
        if self._href is not None:
            self.links.append(_Link(self._href, " ".join("".join(self._text).split())))
        self._href = None

    def close(self) -> None:
        super().close()
        self._close()


def canonical_url(url: str) -> str:
    """``url`` with ``http://leg.wa.gov`` spelled ``https://``; any other URL unchanged.

    The site serves only ``https``, and the harvest knows an href by its URL, so one spelling
    per href is what keeps a recorded document from reading as new (CR 6). Canonicalising
    rather than refusing means an index that writes ``http`` loses no edition (CR 10).
    """
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme == "http" and parts.hostname == LEG_HOST:
        return parts._replace(scheme="https").geturl()
    return url


def _links(html: str, base_url: str) -> list[_Link]:
    parser = _Anchors()
    parser.feed(html)
    parser.close()
    return [_Link(canonical_url(urljoin(base_url, link.href)), link.text) for link in parser.links]


def _media_file(url: str) -> str | None:
    """The file name of a ``leg.wa.gov`` media PDF, else ``None``. ``https`` only, as
    :func:`canonical_url` spells it."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != LEG_HOST:
        return None
    match = _MEDIA_PDF.match(parts.path)
    return match["file"] if match else None


def directory_shaped(url: str) -> bool:
    """``url`` is a ``leg.wa.gov`` media PDF filed as a directory edition."""
    name = _media_file(url)
    return bool(name and _DIRECTORY_FILE.match(name) and not _PICTORIAL.search(name))


def _day_one_year(url: str) -> int | None:
    """The two-digit year of a ``leg.wa.gov`` day-one journal, else ``None``."""
    name = _media_file(url)
    match = _JOURNAL_FILE.match(name) if name else None
    if not match or int(match["day"]) != 1:
        return None
    return int(match["yy"])


def journal_stem_year(stem: str) -> int | None:
    """The two-digit year of a day-one journal's stem (``sj_25_001`` → ``25``), else ``None``."""
    match = _JOURNAL_FILE.match(f"{stem}.pdf")
    return int(match["yy"]) if match and int(match["day"]) == 1 else None


def directory_documents(html: str, base_url: str) -> list[Document]:
    """Every directory edition the page links, once each, in page order."""
    found: dict[str, Document] = {}
    for link in _links(html, base_url):
        if directory_shaped(link.href) and link.href not in found:
            found[link.href] = Document(link.href, document_stem(link.href), link.text)
    if not found:
        raise UnreadableIndex(f"{base_url or 'the page'} links no directory edition")
    return list(found.values())


def journal_year_pages(html: str, chamber_url: str) -> dict[int, str]:
    """The chamber page's year pages, ``{year: url}``."""
    base = urlsplit(chamber_url)
    prefix = base.path if base.path.endswith("/") else f"{base.path}/"
    pages: dict[int, str] = {}
    for link in _links(html, chamber_url):
        parts = urlsplit(link.href)
        if parts.hostname != base.hostname or not parts.path.startswith(prefix):
            continue
        match = _YEAR_SEGMENT.match(parts.path[len(prefix) :])
        if match:
            pages.setdefault(int(match["year"]), link.href)
    if not pages:
        raise UnreadableIndex(f"{chamber_url} links no year page")
    return pages


def day_one_journals(html: str, year_url: str, year: int) -> list[Document]:
    """The day-one journals a year page links for ``year``: normally one per chamber page."""
    found: dict[str, Document] = {}
    for link in _links(html, year_url):
        if _day_one_year(link.href) == year % 100 and link.href not in found:
            found[link.href] = Document(link.href, document_stem(link.href))
    return list(found.values())


def stated_feed(url: str) -> str:
    """The code of the feed an operator-stated URL belongs to, by discovery's own shapes.

    For an issue the index no longer lists but the site still serves (the 2025 day-one
    journals' earlier issues). Raises ``ValueError`` for anything that isn't a ``leg.wa.gov``
    directory edition or day-one journal.
    """
    url = canonical_url(url)
    if directory_shaped(url):
        return DIRECTORY.code
    if _day_one_year(url) is not None:
        return JOURNAL.code
    raise ValueError(f"{url!r} is not a leg.wa.gov directory edition or day-one journal")
