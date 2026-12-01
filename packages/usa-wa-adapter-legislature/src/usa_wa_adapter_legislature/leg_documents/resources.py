"""Resource ids for the directories and day-one journals (#648). Pure strings.

**One edition or issue, one resource.** The Legislature re-issues a document under a new
media key (``sj_25_001`` three times in 2025, ``hj_25_001`` twice), so the id carries the
digest and a re-issue can never overwrite what it revises::

    legdir:<stem>:<sha256[:12]>        legdir:1977-79-1978-telephone-directory:…
    legjournal:<stem>:<sha256[:12]>    legjournal:sj_25_001:d7e025565c75

The **stem** is the file's name without its media key or extension, lowercased. The media key
(``/media/<key>/``) is minted per upload and says nothing about the edition, while the stem is
the edition's own label as the site files it. The link text is not used: it embeds the file
size (``… (PDF 492.8 Kilobytes)``) and is display copy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

#: A telephone-directory edition.
DIRECTORY_RESOURCE_PREFIX = "legdir:"

#: A day-one daily-journal issue.
JOURNAL_RESOURCE_PREFIX = "legjournal:"

_PREFIXES = (DIRECTORY_RESOURCE_PREFIX, JOURNAL_RESOURCE_PREFIX)
_SHA12 = re.compile(r"^[0-9a-f]{12}$")
_STEM = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_OUTSIDE_ALPHABET = re.compile(r"[^a-z0-9._-]+")


@dataclass(frozen=True)
class LegDocumentResource:
    """A parsed ``legdir:`` or ``legjournal:`` resource id."""

    prefix: str
    stem: str
    sha12: str


def document_stem(url: str) -> str:
    """The file's name without its directory, media key or ``.pdf``, lowercased.

    Each run of characters outside the id alphabet (a space, a parenthesis, an en dash)
    becomes one ``-``, and the ends are trimmed, so any file the site names yields a valid
    id (CR 1). Every name on the site in 2026 is already in the alphabet and comes through
    unchanged.
    """
    name = unquote(urlsplit(url.strip()).path).rsplit("/", 1)[-1]
    stem = name[:-4] if name.lower().endswith(".pdf") else name
    stem = _OUTSIDE_ALPHABET.sub("-", stem.lower()).strip("-._")
    if not stem:
        raise ValueError(f"{url!r} names no file")
    return stem


def resource_id(prefix: str, stem: str, sha256: str) -> str:
    """The archive resource id for one edition or issue's bytes."""
    if prefix not in _PREFIXES:
        raise ValueError(f"unknown resource prefix: {prefix!r}")
    if not _STEM.match(stem):
        raise ValueError(f"not a document stem: {stem!r}")
    sha12 = sha256[:12].lower()
    if not _SHA12.match(sha12):
        raise ValueError(f"not a sha256 digest: {sha256!r}")
    return f"{prefix}{stem}:{sha12}"


def parse_resource_id(rid: str) -> LegDocumentResource:
    """Recover the parts of a ``legdir:`` / ``legjournal:`` id; ``ValueError`` otherwise."""
    prefix = next((p for p in _PREFIXES if rid.startswith(p)), None)
    if prefix is None:
        raise ValueError(f"unknown resource_id: {rid!r}")
    stem, sep, sha12 = rid[len(prefix) :].rpartition(":")
    if not sep or not _STEM.match(stem) or not _SHA12.match(sha12):
        raise ValueError(f"malformed resource_id: {rid!r}")
    return LegDocumentResource(prefix=prefix, stem=stem, sha12=sha12)
