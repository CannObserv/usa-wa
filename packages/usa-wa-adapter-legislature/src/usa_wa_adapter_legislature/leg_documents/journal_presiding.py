"""A day-one Senate Journal's presiding President (#695, epic #640): pure parsing.

On a session's first day the President of the Senate calls the Senate to order, and the
Journal's opening says so; the President signs the Journal's last page::

    State Capitol. Lieutenant Governor Denny Heck, President of the
    Senate, called the Senate to order.
    …
    DENNY HECK, President of the Senate

That is the holder's sighting on the term's first day: the interim source for a biennium no
members PDF prints yet (#479 waits for the edition; the owner's rule, 2026-12-05, is no
carry-forward, "we should confirm in the daily journal").

**Read by shape, never by an exact upstream string** (ARCHITECTURE.md):

- the **opening** is page one's first ``<title> <name>, President of the Senate,`` (an
  apposition, so a comma on both sides), read per column with the column's lines joined: the
  office wraps across a line in ``sj_25_001``;
- the **signature** is the last line in the document that is only ``<name>, President of
  the Senate``. The closing index's ``PRESIDENT OF THE SENATE`` heading names no one, so it
  is none;
- the **name** is where the two agree: the opening's last words that fold to the signature's
  (case, accents, punctuation). Their edge is never guessed: an unsigned Journal, or one
  whose signature names someone else, is refused (:data:`PROBLEM_UNSIGNED`,
  :data:`PROBLEM_NAME_CONFLICT`);
- the **title** is the capitalised words before the name, back to the sentence's start (a
  token ending a sentence; a short one, ``Lt.``, is an abbreviation). None is refused
  (:data:`PROBLEM_UNTITLED`); which title holds the office how is the pipeline's.

A Pro Tem who opens the session prints no President, and reads :data:`PROBLEM_NO_OPENING`:
the Journal witnesses no President that day, and nothing is guessed. The chamber and the day
are the document's own, read as #675 reads them.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date

import pdfplumber

from usa_wa_adapter_legislature.leg_documents.journal_officers import (
    UNREADABLE_PDF,
    chamber_of,
    column_lines,
    day_of,
)
from usa_wa_adapter_legislature.roster_pdf.extraction import page_words
from usa_wa_adapter_legislature.roster_pdf.normalize import PageWords
from usa_wa_common.names import fold_token

#: Page one prints no ``…, President of the Senate,``: no President opened the session.
PROBLEM_NO_OPENING = "no_opening"
#: No line signs the Journal as the President of the Senate.
PROBLEM_UNSIGNED = "unsigned"
#: The opening's name is not the signature's.
PROBLEM_NAME_CONFLICT = "name_conflict"
#: The opening prints a name and no title before it.
PROBLEM_UNTITLED = "untitled"

#: How many leading pages are read: page one, and the running heads the chamber is read from.
HEAD_PAGES = 3
#: How far back from the last page the signature is looked for. ``sj_25_001`` signs on its
#: sixth page from the end, before its index.
TAIL_PAGES = 15

_OFFICE = r"President\s+of\s+the\s+Senate"
_OPENING = re.compile(rf",\s*{_OFFICE}\s*,", re.IGNORECASE)
_SIGNATURE = re.compile(rf"^(?P<name>[^,]+?),\s*{_OFFICE}\s*$", re.IGNORECASE)
_NAME_TOKEN = re.compile(r"^[^\W\d_](?:[^\W\d_]|['’.-])*$")
#: A sentence ends at a token closing with one of these, or at a clause's comma.
_BOUNDARY = (".", ",", ";", ":", "!", "?")
#: An abbreviation (``Lt.``) is this many letters or fewer before its stop.
_ABBREVIATION = 3


@dataclass(frozen=True)
class PresidingReading:
    """What one Journal issue says of its presiding President.

    ``printed_name`` is the name as the opening prints it (``Denny Heck``), ``title`` the
    words before it (``Lieutenant Governor``), ``signed_name`` the signature's
    (``DENNY HECK``). ``problem`` says why no President is read; ``printed_name`` and
    ``title`` are then ``None``."""

    chamber: str | None
    day: date | None
    printed_name: str | None
    title: str | None
    signed_name: str | None
    problem: str | None


def _folded(tokens: Iterable[str]) -> tuple[str, ...]:
    return tuple(t for t in (fold_token(token) for token in tokens) if t)


def _signature(pages: Sequence[PageWords]) -> str | None:
    """The last line in the document that signs it as the President of the Senate."""
    for page in reversed(pages):
        for column in reversed(column_lines(page)):
            for line in reversed(column):
                match = _SIGNATURE.match(line.strip())
                if match is None:
                    continue
                tokens = match["name"].split()
                if tokens and all(_NAME_TOKEN.match(token) for token in tokens):
                    return " ".join(tokens)
    return None


def _opening(page: PageWords) -> list[str] | None:
    """The words before page one's first ``, President of the Senate,``, or ``None``."""
    for column in column_lines(page):
        match = _OPENING.search(" ".join(column))
        if match is not None:
            return " ".join(column)[: match.start()].split()
    return None


def _ends_sentence(token: str) -> bool:
    if token.endswith("."):
        return len(token.rstrip(".")) > _ABBREVIATION
    return token.endswith(_BOUNDARY)


def _title(words: Sequence[str]) -> str | None:
    """The capitalised words before the name, back to the sentence's start."""
    title: list[str] = []
    for token in reversed(words):
        if not token[:1].isupper() or _ends_sentence(token):
            break
        title.insert(0, token)
    return " ".join(title) or None


def read_presiding(pages: Sequence[PageWords]) -> PresidingReading:
    """One Journal issue's pages (page one first; any later pages, in order) → its
    presiding President, or why none is read."""
    chamber, day = chamber_of(pages), day_of(pages)
    signed = _signature(pages)
    opening = _opening(pages[0]) if pages else None

    def refused(problem: str) -> PresidingReading:
        return PresidingReading(chamber, day, None, None, signed, problem)

    if opening is None:
        return refused(PROBLEM_NO_OPENING)
    if signed is None:
        return refused(PROBLEM_UNSIGNED)
    width = len(signed.split())
    name = opening[-width:]
    if len(opening) < width or _folded(name) != _folded(signed.split()):
        return refused(PROBLEM_NAME_CONFLICT)
    title = _title(opening[:-width])
    if title is None:
        return refused(PROBLEM_UNTITLED)
    return PresidingReading(chamber, day, " ".join(name), title, signed, None)


def read_journal_presiding(wire: bytes) -> PresidingReading | None:
    """An archived Journal issue's bytes → its presiding President; ``None`` where the
    document is no readable PDF (``UNREADABLE_PDF``), for the caller to name.

    Reads :data:`HEAD_PAGES` pages and then back from the last page to the signature, at
    most :data:`TAIL_PAGES`: a few seconds an issue, never the whole Journal's forty."""
    try:
        with pdfplumber.open(io.BytesIO(wire)) as pdf:
            count = len(pdf.pages)
            head = [page_words(pdf.pages[i], i + 1) for i in range(min(HEAD_PAGES, count))]
            tail: list[PageWords] = []
            for index in range(count - 1, max(HEAD_PAGES, count - TAIL_PAGES) - 1, -1):
                tail.insert(0, page_words(pdf.pages[index], index + 1))
                if _signature(tail[:1]) is not None:
                    break
    except UNREADABLE_PDF:
        return None
    return read_presiding([*head, *tail])
