"""The digest parser (#761): a title's or chapter's caption, then its rows in legal order.

A **chapter file is the chapter's digest** and a **title file the title's** (audit, findings 4
and 7). Both have the same shape::

    <!-- field: Citations -->Chapter 15.140 RCW<!-- field: -->        (or "Title 15 RCW")
    <!-- field: CaptionsTitles -->HEMP PRODUCTION<!-- field: -->
    <table> rows: [HTML/PDF buttons] · cite · caption </table>

What the parser takes as structure, never as rows (findings 8 and 10):

- **Headings:** a row of one cell (``ARTICLE I—DEFINITIONS`` in 69.50).
- **Notes:** the trailing ``NOTES:`` block sits outside the table and is never read. A part's
  heading may hold a table of its own, of editorial lines ("Note: … moved to chapter 296-803
  WAC"; 41 rows in eight WAC chapters, 2026-12-26). A row there of two cells is no section where
  no number stands as a cite would or leads the text, and no link names a section the text
  doesn't print. Nor is a row with no cite or caption whose links name no section (one, in 230-10
  WAC). Both are told by their shape, not their words, and kept in :attr:`Digest.notes`.
- **Dispositions:** a WAC digest ends in a second table, ``DISPOSITION OF SECTIONS FORMERLY
  CODIFIED IN THIS TITLE``, whose rows are cites too. Every cite row after the first table, or
  under that heading, is :data:`RETIRED_FORMERLY_CODIFIED`: a digest whose every row left the
  code has no list before the block. On a title's page the block heads each chapter that left
  (``Chapter 98-08``, sometimes ``Chapter 132M-125 WAC``): :attr:`Digest.formerly_codified`. A
  number used again is headed there and listed above it, so what stands above the block is
  kept apart (:attr:`Digest.listed_text`).
- **A listed row that says it left the code** (``Repealed.``, ``Expired.``, ``Decodified.``,
  ``Recodified as …``) is retired too (spec § Dataset contracts), with that word.

So :attr:`Digest.current` is the code's current list; :attr:`Digest.retired` is kept for P3.
Each row keeps its **ordinal**, its place in the digest from 1: legal order, which no numeric
sort gives (``.401`` < ``.4011`` < ``.402``).

**A cite that doesn't fit** its shape (or belongs to another chapter) is counted in
:attr:`Digest.unread`, never dropped silently (CR 57); in a table after the current list's (a
disposition, a table of session laws in a title's notes) it loses no section, and is counted
apart in :attr:`Digest.unread_after_list`. Title 62A's chapters are headed
``Article 1``, which names no chapter: :attr:`Digest.cite` is then ``None`` and the rows' own
cites say whose they are (the pipeline's ``ocr_chapters_cite_mismatch`` checks them). A digest
with **no caption and no rows of any kind** is unreadable (:attr:`Digest.readable`): the spec's
"newest wire that parses".

**Links are never followed.** Every one points to ``app.leg.wa.gov``, which ``robots.txt``
disallows; their text is read, and, for a row whose cite fits no shape, which section they name.
A caption keeps its ``—`` and becomes one space for each run of whitespace.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from usa_wa_adapter_legislature.ocrfiles.resources import (
    is_chapter,
    is_section,
    is_title,
    within,
)

#: A row in the block of sections formerly codified (the WAC's dispositions).
RETIRED_FORMERLY_CODIFIED = "formerly-codified"

_SPACE = re.compile(r"\s+")
_CITATION = re.compile(r"^(?:Title|Chapter)\s+(\S+)\s+(RCW|WAC)$", re.IGNORECASE)
_RETIRED = re.compile(
    r"^(?:(?P<word>Repealed|Expired|Decodified)\.(?:\s|$)|(?P<recodified>Recodified) as\b)",
    re.IGNORECASE,
)
#: The heading of the block of dispositions, the last text above its table: a caption or a note
#: further up that says as much doesn't start the block.
_DISPOSITIONS = re.compile(
    r"\bdispositions?\s+of\s+(?:\w+\s+){1,3}formerly\s+codified\b[^.,:;()]*$", re.IGNORECASE
)
#: A chapter's own heading in that block. Title 460 prints one ``Chapter 33A``, which names none.
_FORMER_CHAPTER = re.compile(r"^Chapter\s+(\S+)(?:\s+(?:RCW|WAC))?$", re.IGNORECASE)
#: The section a row's HTML and PDF links name.
_LINKED = re.compile(r"[?&]cite=([^&]*)")
#: Text whose first letter or digit is a digit, as a cite's is (``§ 15.99:010 Fees.``).
_LEADS_WITH_NUMBER = re.compile(r"[\W_]*\d")
_FIELD = re.compile(r"^\s*field:\s*(\w*)\s*$")


@dataclass(frozen=True)
class DigestRow:
    """One row: its place in the digest, its cite, its caption, and why it left the code."""

    ordinal: int
    cite: str
    caption: str
    retired: str | None


@dataclass(frozen=True)
class Digest:
    """One digest, read."""

    cite: str | None
    caption: str | None
    rows: tuple[DigestRow, ...]
    headings: tuple[str, ...]
    #: Rows that fit no shape, in the current list's table or before it: a section may be lost.
    unread: tuple[str, ...]
    #: Those in a later table, which holds nothing current.
    unread_after_list: tuple[str, ...]
    #: Those of the current list that are no section: editorial lines, and blank ones.
    notes: tuple[str, ...]
    #: The chapters a title's digest heads as formerly codified in it.
    formerly_codified: tuple[str, ...]
    #: All the page's text above its dispositions, read as rows or not; the whole page's with
    #: none.
    listed_text: str

    @property
    def current(self) -> tuple[DigestRow, ...]:
        """The rows still in the code."""
        return tuple(r for r in self.rows if r.retired is None)

    @property
    def retired(self) -> tuple[DigestRow, ...]:
        """The rows that left it: repealed and the rest, and the formerly-codified block."""
        return tuple(r for r in self.rows if r.retired is not None)

    @property
    def readable(self) -> bool:
        """Whether this is a digest at all: a caption, or rows of any kind."""
        rows = self.rows or self.unread or self.unread_after_list or self.notes
        return self.caption is not None or bool(rows)


@dataclass
class _Row:
    #: Its outermost table's place on the page.
    table: int
    #: Whether it stands in a table inside another's cell.
    nested: bool
    cells: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)


@dataclass
class _Collected:
    fields: dict[str, list[str]] = field(default_factory=dict)
    rows: list[_Row] = field(default_factory=list)
    #: The first table under the dispositions' heading.
    dispositions: int | None = None
    #: The page's text before that table.
    listed: list[str] = field(default_factory=list)


class _Reader(HTMLParser):
    """Collects the citation and caption fields, each table row's cell texts, and where the
    dispositions start."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out = _Collected()
        self._field: str | None = None
        self._table = -1
        self._row: _Row | None = None
        self._cell: list[str] | None = None
        #: The row and cell each open table stands in, outermost first.
        self._outer: list[tuple[_Row | None, list[str] | None]] = []
        #: The text since the last table.
        self._between: list[str] = []

    def handle_comment(self, data: str) -> None:
        match = _FIELD.match(data)
        if match is not None:
            self._field = match[1] or None
            if self._field is not None:
                self.out.fields.setdefault(self._field, [])

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._outer.append((self._row, self._cell))
            self._row = self._cell = None
            if len(self._outer) == 1:
                self._table += 1
                heading = _clean(" ".join(self._between))
                if self.out.dispositions is None and _DISPOSITIONS.search(heading):
                    self.out.dispositions = self._table
                self._between = []
        elif tag == "tr" and self._outer:
            self._end_row()
            self._row = _Row(self._table, nested=len(self._outer) > 1)
        elif tag == "td" and self._row is not None:
            self._end_cell()
            self._cell = []
        elif tag == "a" and self._row is not None:
            self._row.links.append(dict(attrs).get("href") or "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "table" and self._outer:
            self._end_row()
            self._row, self._cell = self._outer.pop()
        elif tag == "td":
            self._end_cell()
        elif tag == "tr":
            self._end_row()

    # HTML lets the next cell, row or ``</table>`` close what the last one left open.
    def _end_cell(self) -> None:
        if self._cell is not None and self._row is not None:
            self._row.cells.append(_clean("".join(self._cell)))
            self._cell = None

    def _end_row(self) -> None:
        self._end_cell()
        if self._row is not None:
            self.out.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self.out.dispositions is None:
            self.out.listed.append(data)
        if self._cell is not None:
            self._cell.append(data)
        if not self._outer:
            self._between.append(data)
        if self._field is not None:
            self.out.fields[self._field].append(data)


def _clean(text: str) -> str:
    return _SPACE.sub(" ", text).strip()


def _field_text(collected: _Collected, name: str) -> str | None:
    return _clean("".join(collected.fields.get(name, []))) or None


def _own_cite(citation: str | None, label: str) -> str | None:
    """``Chapter 15.140 RCW`` → ``15.140``; ``Title 15 RCW`` → ``15``."""
    match = _CITATION.match(citation or "")
    if match is None or match[2].upper() != label:
        return None
    number = match[1]
    code = label.lower()
    return number if is_title(number) or is_chapter(code, number) else None


def _fits(code: str, own: str | None, cite: str) -> bool:
    """A row's cite fits the digest: a chapter of this title, or a section of this chapter.
    With no cite of its own (Title 62A's ``Article 1``), any that has a shape."""
    if own is None:
        return is_chapter(code, cite) or is_section(code, cite)
    if is_title(own):
        return is_chapter(code, cite) and within(own, cite)
    return is_section(code, cite) and within(own, cite)


def _is_note(row: _Row) -> bool:
    """Whether a row whose cite fits no shape is no section at all (module docstring). Anything
    that may be one a misprint hides stays unread: a number where a cite would stand, or
    leading the text; a link that names a section its text doesn't (a note prints the cites it
    links); or, in the list's own rows, a caption with no cite."""
    lead, text = row.cells[-2], row.cells[-1]
    named = [match and match[1] for match in map(_LINKED.search, row.links)]
    if len(row.cells) == 2:
        if any(cite and cite not in text for cite in named):
            return False
        return row.nested and not re.search(r"\d", lead) and not _LEADS_WITH_NUMBER.match(text)
    return not lead and not text and bool(named) and set(named) == {""}


def _retired_word(caption: str) -> str | None:
    match = _RETIRED.match(caption)
    if match is None:
        return None
    return (match["word"] or match["recodified"]).lower()


def parse_digest(wire: bytes, label: str) -> Digest:
    """Read one title or chapter digest of the ``label`` code (``RCW`` or ``WAC``)."""
    reader = _Reader()
    reader.feed(wire.decode("utf-8", errors="replace").lstrip("\ufeff"))
    reader.close()
    collected = reader.out
    code = label.lower()
    own = _own_cite(_field_text(collected, "Citations"), label)
    first_table: int | None = None
    rows: list[DigestRow] = []
    headings: list[str] = []
    unread: list[str] = []
    unread_after_list: list[str] = []
    notes: list[str] = []
    formerly_codified: list[str] = []
    for row in collected.rows:
        table, cells = row.table, row.cells
        texts = [c for c in cells if c]
        if not texts:
            continue
        disposed = collected.dispositions is not None and table >= collected.dispositions
        if len(cells) == 1:
            headings.append(texts[0])
            former = _FORMER_CHAPTER.match(texts[0]) if disposed else None
            if former is not None and own is not None and is_title(own):
                if _fits(code, own, former[1]):
                    formerly_codified.append(former[1])
            continue
        cite, caption = cells[-2], cells[-1]
        after = disposed or (first_table is not None and table > first_table)
        if not _fits(code, own, cite):
            kept = unread_after_list if after else notes if _is_note(row) else unread
            kept.append(" ".join(texts))
            continue
        if first_table is None and not disposed:
            first_table = table
        retired = RETIRED_FORMERLY_CODIFIED if after else _retired_word(caption)
        ordinal = len(rows) + len(unread) + len(unread_after_list) + len(notes) + 1
        rows.append(DigestRow(ordinal, cite, caption, retired))
    return Digest(
        cite=own,
        caption=_field_text(collected, "CaptionsTitles"),
        rows=tuple(rows),
        headings=tuple(headings),
        unread=tuple(unread),
        unread_after_list=tuple(unread_after_list),
        notes=tuple(notes),
        formerly_codified=tuple(formerly_codified),
        listed_text=_clean(" ".join(collected.listed)),
    )
