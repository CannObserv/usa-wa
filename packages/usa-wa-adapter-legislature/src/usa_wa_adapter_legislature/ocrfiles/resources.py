"""Resource ids and entry URLs for the OCR file server (#761, spec § Layering). Pure strings.

Ids carry the code's citation prefix (``rcw``, ``wac``), so the two sources' keys never
collide::

    rcw-publish            wac-publish             publish-info
    rcw-root               wac-root                the code's root listing
    rcw-title:<title>      wac-title:<title>       a title's listing
    rcw-title-digest:<t>   wac-title-digest:<t>    a title's digest
    rcw-digest:<chapter>   wac-digest:<chapter>    a chapter's digest

    rcw-chapter:<chapter>  wac-chapter:<chapter>   a chapter's listing: its section files
    rcw-section:<cite>     wac-section:<cite>      a section's text (#762; in the text store)

**A cite is text, never a number** (spec § Entities): ``15.14`` and ``15.140`` are different
chapters, leading zeros stay (``15.04``) and letters stay, upper case (``9A``, ``43.20A``). The
shape check is tolerant: a run of digits with optional letters per part. A section's hyphen
stays too (``62A.1-101``), so never split a cite on ``.`` alone: ask :func:`within`.

Only the two entry points are URLs built here: every other URL is an href the server's own
listing gave (:func:`~usa_wa_adapter_legislature.ocrfiles.listing.digest_url`), because its
directory names are padded and a URL rebuilt from a cite would key on the padding.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

#: The file server. ``robots.txt`` is 404 (#643, re-checked 2026-12-21).
HOST = "lawfilesext.leg.wa.gov"
BASE_URL = f"https://{HOST}/Law/"

#: The citation prefixes, one per code: the statutes (RCW) and agency rules (WAC).
RCW = "rcw"
WAC = "wac"
CODES = (RCW, WAC)

KIND_PUBLISH = "publish"
KIND_ROOT = "root"
KIND_TITLE = "title"
KIND_TITLE_DIGEST = "title-digest"
KIND_DIGEST = "digest"
KIND_CHAPTER = "chapter"
KIND_SECTION = "section"

#: The kinds whose id carries a number, and which number: a title's, a chapter's or a section's.
_NUMBERED = {
    KIND_TITLE: "title",
    KIND_TITLE_DIGEST: "title",
    KIND_DIGEST: "chapter",
    KIND_CHAPTER: "chapter",
    KIND_SECTION: "section",
}

_PART = r"\d+[A-Z]*"
_TITLE = re.compile(rf"^{_PART}$")
#: A chapter is a title and one more part: ``15.140`` in the RCW, ``314-55`` in the WAC.
_CHAPTER = {RCW: re.compile(rf"^{_PART}\.{_PART}$"), WAC: re.compile(rf"^{_PART}-{_PART}$")}
#: A section is a chapter and one more part: ``69.50.4011``, ``314-55-083``. The RCW's last part
#: may follow a hyphen: Title 62A keeps the Uniform Commercial Code's own numbers, ``62A.1-101``.
_SECTION = {
    RCW: re.compile(rf"^{_PART}\.{_PART}[.-]{_PART}$"),
    WAC: re.compile(rf"^{_PART}-{_PART}-{_PART}$"),
}

_ID = re.compile(
    r"^(?P<code>[a-z]+)-(?P<kind>publish|root|title-digest|title|digest|chapter|section)"
    r"(?::(?P<n>.+))?$"
)


@dataclass(frozen=True)
class OcrResource:
    """A parsed resource id: the code, the kind and, for a title, chapter or section, its
    number."""

    code: str
    kind: str
    number: str | None


def _check_code(code: str) -> None:
    if code not in CODES:
        raise ValueError(f"unknown code: {code!r} (expected one of {CODES})")


def is_title(number: str) -> bool:
    """Whether ``number`` has a title's shape (``15``, ``9A``, ``314``)."""
    return bool(_TITLE.match(number))


def is_chapter(code: str, number: str) -> bool:
    """Whether ``number`` has a chapter's shape in ``code``."""
    _check_code(code)
    return bool(_CHAPTER[code].match(number))


def is_section(code: str, number: str) -> bool:
    """Whether ``number`` has a section's shape in ``code``."""
    _check_code(code)
    return bool(_SECTION[code].match(number))


def within(parent: str, number: str) -> bool:
    """Whether ``number`` belongs to ``parent``: a chapter to its title, a section to its
    chapter. Either separator counts, as both follow an RCW chapter (``69.50.401``,
    ``62A.1-101``); whether ``number`` has its code's shape is the shape checks' to say."""
    return number.startswith((f"{parent}.", f"{parent}-"))


def _numbered(code: str, kind: str, number: str) -> str:
    _check_code(code)
    level = _NUMBERED[kind]
    if level == "title":
        ok = is_title(number)
    else:
        ok = is_chapter(code, number) if level == "chapter" else is_section(code, number)
    if not ok:
        raise ValueError(f"{number!r} is not a {code} {level}")
    return f"{code}-{kind}:{number}"


def publish_id(code: str) -> str:
    """The code's publish-info file."""
    _check_code(code)
    return f"{code}-{KIND_PUBLISH}"


def root_id(code: str) -> str:
    """The code's root listing: its title directories."""
    _check_code(code)
    return f"{code}-{KIND_ROOT}"


def title_listing_id(code: str, title: str) -> str:
    """A title's listing: its digest directory and its chapter directories."""
    return _numbered(code, KIND_TITLE, title)


def title_digest_id(code: str, title: str) -> str:
    """A title's digest: its caption and its chapters with theirs."""
    return _numbered(code, KIND_TITLE_DIGEST, title)


def chapter_digest_id(code: str, chapter: str) -> str:
    """A chapter's digest: its caption and its sections with theirs."""
    return _numbered(code, KIND_DIGEST, chapter)


def chapter_listing_id(code: str, chapter: str) -> str:
    """A chapter's listing: its digest file and its section files."""
    return _numbered(code, KIND_CHAPTER, chapter)


def section_id(code: str, cite: str) -> str:
    """A section's text, as served."""
    return _numbered(code, KIND_SECTION, cite)


def parse_resource_id(rid: str) -> OcrResource:
    """Recover an id's parts; ``ValueError`` for anything this module didn't build."""
    match = _ID.match(rid)
    if match is None or match["code"] not in CODES:
        raise ValueError(f"not an OCR resource id: {rid!r}")
    code, kind, number = match["code"], match["kind"], match["n"]
    if kind in _NUMBERED:
        if number is None or _numbered(code, kind, number) != rid:
            raise ValueError(f"malformed OCR resource id: {rid!r}")
    elif number is not None:
        raise ValueError(f"malformed OCR resource id: {rid!r}")
    return OcrResource(code=code, kind=kind, number=number)


def publish_info_url(code: str) -> str:
    """``LawPublishInfo/RcwPublishInfo.xml`` or ``…/WacPublishInfo.xml``."""
    _check_code(code)
    return f"{BASE_URL}LawPublishInfo/{code.capitalize()}PublishInfo.xml"


def root_url(code: str) -> str:
    """``RCW/`` or ``WAC/``."""
    _check_code(code)
    return f"{BASE_URL}{code.upper()}/"


def https_url(url: str) -> str:
    """``url`` on the file server, its scheme made ``https``: WSL's wire URLs for this host are
    ``http://``, and each one costs a 301 (#748's measurement). ``ValueError`` for any other
    host, ``app.leg.wa.gov`` above all (``robots.txt``: ``Disallow: /``)."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or parts.hostname != HOST:
        raise ValueError(f"not a {HOST} URL: {url!r}")
    return urlunsplit(("https", *parts[1:]))
