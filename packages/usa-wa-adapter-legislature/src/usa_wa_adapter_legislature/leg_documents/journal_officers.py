"""A day-one Journal's adopted committee list (#675, epic #640): pure parsing.

On a session's first day each chamber adopts its standing committees, and the Journal prints
the list (House under an announcement, Senate under a motion), one block a committee::

    Early Learning & K-12 Education (9) -- Wellman, Chair; Nobles, Vice Chair, K-12;
    Wilson, C., Vice Chair, Early Learning; *Harris; Cortes; …
    * Ranking Member

**Read by shape, never by an exact upstream string** (ARCHITECTURE.md):

- a **block** opens at ``<name> (<size>) --`` and holds ``;``-separated entries. The printed
  size is the block's own checksum: a block that misses it, or holds an entry that is no name,
  is refused whole (:data:`PROBLEM_SIZE_MISMATCH`, :data:`PROBLEM_ENTRY_UNREADABLE`). The
  **list** is one run of blocks, its legend directly under it; a line inside it that belongs
  to no block refuses both blocks beside it (:data:`PROBLEM_LINE_UNPLACED`);
- an **entry** is a surname, the initials the chamber prints to tell two members apart
  (``Wilson, C.``; ``Hunt, V``), and a title: inline after the name, or the **legend's** for a
  starred entry. A star the legend does not explain keeps its stars as its title, for the
  caller to refuse; the title is never guessed. A trailing party tag (``(D)``) is dropped;
- the **chamber** is the one the running heads name, and the **day** the first dated line of
  page one. Neither comes from the file's name, so a later biennium's issue reads unchanged;
- **running heads** are dropped by recurrence, never by their text: a line that tops a
  column on three pages or more. Two of ``sj_25_001``'s issues break the list across a page.

Titles are left as printed: :func:`~usa_wa_adapter_legislature.committee_actions.officers.
classify_position` reads them, as it reads a CAS signer's. Nothing here names a member or a
committee by id: the Journal prints names only, and the join is the pipeline's.

:func:`document_modified_at` is the document's own evidence of which issue is latest. The
Legislature re-issues a Journal under a new media key, and the archive's fetch order says
nothing about which revision stands.
"""

from __future__ import annotations

import io
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone

import pdfplumber
from pdfplumber.utils.exceptions import MalformedPDFException, PdfminerException

from usa_wa_adapter_legislature.roster_pdf.extraction import extract_pages
from usa_wa_adapter_legislature.roster_pdf.normalize import PageWords, Word

#: The block's entries do not number its printed size.
PROBLEM_SIZE_MISMATCH = "size_mismatch"
#: An entry is no name (a digit, a star beside an inline title): the block is not a list.
PROBLEM_ENTRY_UNREADABLE = "entry_unreadable"
#: A line inside the list belongs to no block: a wrapped committee name, or the tail of the
#: block before. Which, is never guessed: both blocks beside it are refused.
PROBLEM_LINE_UNPLACED = "line_unplaced"

#: What a document that is no readable PDF raises. pdfplumber wraps every pdfminer error, on
#: opening the file, iterating its pages and laying one out, in ``PdfminerException``. Read
#: as unreadable, never raised: one bad issue must not fail the night (#675 CR 2).
UNREADABLE_PDF = (PdfminerException, MalformedPDFException)

CHAMBER_HOUSE = "House"
CHAMBER_SENATE = "Senate"

#: Words on one printed line sit within this many points of each other's ``top``.
_LINE_TOLERANCE = 3.0
#: How many lines at the top of a column may be a running head.
_HEAD_LINES = 2
#: A head recurs; a line of the body does not. Three pages is the least that says so.
_HEAD_RECURRENCE = 3
#: How far above the first block a line may state the list's own date.
_PREAMBLE_LINES = 4
#: How many of page one's lines may hold the day.
_DAY_LINES = 10

_BLOCK_HEAD = re.compile(r"^(?P<name>\S.*?)\s*\((?P<size>\d+)\)\s*(?:-{2,}|[–—])\s*(?P<rest>.*)$")
_LEGEND = re.compile(r"^(?P<stars>\*+)\s+(?P<title>\S.*)$")
_PARTY_TAG = re.compile(r"\s*\([A-Z]{1,3}\)\s*$")
_SURNAME = re.compile(r"^[^\W\d_](?:[^\W\d_]|[ .'’-])*$")
_INITIALS = re.compile(r"^(?:[A-Z]\.?){1,3}$")
_MONTH_DATE = re.compile(r"\b([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})\b")
_NUMERIC_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_PDF_DATE = re.compile(
    r"^D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?"
    r"(?:(Z)|([+-])(\d{2})'?(\d{2})?'?)?"
)


@dataclass(frozen=True)
class AdoptedEntry:
    """One name in a committee's block.

    ``printed`` is the name as the Journal prints it (``Wilson, C.``); ``initials`` its
    letters alone; ``position`` the title as printed — inline, the legend's for a starred
    entry, the bare stars where no legend explains them — and ``None`` for a plain member."""

    printed: str
    surname: str
    initials: str | None
    position: str | None


@dataclass(frozen=True)
class AdoptedCommittee:
    """One committee's block: its printed name and size, and its entries in printed order.
    ``problem`` says why a block was refused, and such a block has no entries."""

    name: str
    size: int
    entries: tuple[AdoptedEntry, ...]
    problem: str | None = None


@dataclass(frozen=True)
class AdoptedList:
    """What one Journal issue adopts: the chamber and day it states (``None`` where it
    states neither readably), the date the list prints for itself, and the blocks."""

    chamber: str | None
    day: date | None
    list_as_of: date | None
    committees: tuple[AdoptedCommittee, ...]


def printed_lines(words: Sequence[Word]) -> list[str]:
    """Words → printed lines, top to bottom, each left to right."""
    grouped: list[tuple[float, list[Word]]] = []
    for word in sorted(words, key=lambda w: (w.top, w.x0)):
        if grouped and abs(word.top - grouped[-1][0]) <= _LINE_TOLERANCE:
            grouped[-1][1].append(word)
        else:
            grouped.append((word.top, [word]))
    return [" ".join(w.text for w in sorted(line, key=lambda w: w.x0)) for _, line in grouped]


def column_lines(page: PageWords) -> tuple[list[str], list[str]]:
    """A two-column page's lines, left column then right. A word belongs to the column its
    middle sits in, so a line never reads across the gutter."""
    middle = page.width / 2
    left = [w for w in page.words if (w.x0 + w.x1) / 2 < middle]
    right = [w for w in page.words if (w.x0 + w.x1) / 2 >= middle]
    return printed_lines(left), printed_lines(right)


def _head_key(line: str) -> str:
    """A line with its digits gone: a running head differs page to page only by them."""
    return " ".join(re.sub(r"\d", "", line).split())


def without_running_heads(columns: Sequence[Sequence[str]]) -> list[str]:
    """Every column's lines as one stream, the running heads dropped.

    A running head is a line among a column's first :data:`_HEAD_LINES` whose text, digits
    aside, tops :data:`_HEAD_RECURRENCE` columns or more. No head's text is known here."""
    tops = Counter(_head_key(line) for column in columns for line in column[:_HEAD_LINES])
    heads = {key for key, count in tops.items() if count >= _HEAD_RECURRENCE}
    stream: list[str] = []
    for column in columns:
        for index, line in enumerate(column):
            if index < _HEAD_LINES and _head_key(line) in heads:
                continue
            stream.append(line)
    return stream


def chamber_of(pages: Sequence[PageWords]) -> str | None:
    """The chamber the running heads name: the one whose name tops three pages or more,
    and at least twice as many as the other's."""
    seen: Counter = Counter()
    for page in pages:
        words = {
            w.lower() for line in printed_lines(page.words)[:_HEAD_LINES] for w in line.split()
        }
        seen.update(c for c in (CHAMBER_HOUSE, CHAMBER_SENATE) if c.lower() in words)
    house, senate = seen[CHAMBER_HOUSE], seen[CHAMBER_SENATE]
    most, fewer = max(house, senate), min(house, senate)
    if most < _HEAD_RECURRENCE or most < 2 * fewer:
        return None
    return CHAMBER_HOUSE if house > senate else CHAMBER_SENATE


def _month_date(line: str) -> date | None:
    for month, day, year in _MONTH_DATE.findall(line):
        try:
            return datetime.strptime(f"{month.title()} {day} {year}", "%B %d %Y").date()
        except ValueError:
            continue
    return None


def day_of(pages: Sequence[PageWords]) -> date | None:
    """The first dated line of page one: the day the Journal records."""
    if not pages:
        return None
    for line in printed_lines(pages[0].words)[:_DAY_LINES]:
        if (found := _month_date(line)) is not None:
            return found
    return None


def _numeric_date(lines: Sequence[str]) -> date | None:
    for line in lines:
        for month, day, year in _NUMERIC_DATE.findall(line):
            try:
                return date(int(year), int(month), int(day))
            except ValueError:
                continue
    return None


def _entries(text: str) -> list[str]:
    return [part.strip() for part in text.split(";")]


def _complete(text: str, size: int) -> bool:
    """The block holds its printed size and its last entry is whole."""
    return len(_entries(text)) == size and not text.rstrip().endswith((";", ","))


def _entry(raw: str, legend: dict[int, str]) -> AdoptedEntry | None:
    """One ``;``-separated entry, or ``None`` if it is no name."""
    text = raw.lstrip("*")
    stars = len(raw) - len(text)
    parts = [part.strip() for part in _PARTY_TAG.sub("", text).split(",")]
    surname, rest = parts[0], parts[1:]
    if not _SURNAME.match(surname):
        return None
    initials = None
    if rest and _INITIALS.match(rest[0]):
        initials, rest = re.sub(r"[^A-Za-z]", "", rest[0]), rest[1:]
    inline = ", ".join(rest) or None
    if stars and inline:
        return None  # a starred entry with an inline title: never seen, never guessed
    return AdoptedEntry(
        printed=surname if initials is None else f"{surname}, {parts[1]}",
        surname=surname,
        initials=initials,
        position=legend.get(stars, "*" * stars) if stars else inline,
    )


@dataclass
class _Block:
    """One block as read: its head's name and size, its text, and why it is refused."""

    name: str
    size: int
    text: str
    problem: str | None = None


def _committee(block: _Block, legend: dict[int, str]) -> AdoptedCommittee:
    if block.problem is not None:
        return AdoptedCommittee(block.name, block.size, (), block.problem)
    raw = _entries(block.text)
    if len(raw) != block.size:
        return AdoptedCommittee(block.name, block.size, (), PROBLEM_SIZE_MISMATCH)
    entries = [_entry(part, legend) for part in raw]
    if any(entry is None for entry in entries):
        return AdoptedCommittee(block.name, block.size, (), PROBLEM_ENTRY_UNREADABLE)
    return AdoptedCommittee(block.name, block.size, tuple(e for e in entries if e is not None))


def _block_at(lines: Sequence[str], index: int) -> tuple[_Block, int] | None:
    """The block whose head is ``lines[index]`` and the line after it, or ``None``. A block
    runs from its head to its printed size, and never past the next head or a legend line."""
    head = _BLOCK_HEAD.match(lines[index])
    if head is None:
        return None
    size, text = int(head["size"]), head["rest"]
    index += 1
    while (
        index < len(lines)
        and not _complete(text, size)
        and len(_entries(text)) <= size
        and not _BLOCK_HEAD.match(lines[index])
        and not _LEGEND.match(lines[index])
    ):
        text = f"{text} {lines[index]}".strip()
        index += 1
    return _Block(head["name"], size, text), index


def _blocks(lines: Sequence[str]) -> tuple[list[_Block], int | None, int]:
    """``(blocks, first head's line, the line after the list)``.

    **The list is one run of blocks** from the first head (#675 CR 5): it ends at a legend
    line, or at a line in no block that no head or legend follows. A block-shaped line past
    it (a bill, a roll call) is none of it. A line in no block *inside* the run, one a head or
    the legend follows, is a wrapped name or the tail of the block before: both blocks beside
    it are refused, :data:`PROBLEM_LINE_UNPLACED`, and the list reads on (CR 6)."""
    first = next((i for i, line in enumerate(lines) if _BLOCK_HEAD.match(line)), None)
    if first is None:
        return [], None, 0
    blocks: list[_Block] = []
    unplaced = False
    index = first
    while index < len(lines):
        found = _block_at(lines, index)
        if found is not None:
            block, index = found
            block.problem = PROBLEM_LINE_UNPLACED if unplaced else None
            blocks.append(block)
            unplaced = False
            continue
        if _LEGEND.match(lines[index]):
            break
        after = lines[index + 1] if index + 1 < len(lines) else ""
        if not (_BLOCK_HEAD.match(after) or _LEGEND.match(after)):
            break
        blocks[-1].problem = PROBLEM_LINE_UNPLACED
        unplaced = bool(_BLOCK_HEAD.match(after))
        index += 1
    return blocks, first, index


def _legend(lines: Sequence[str], start: int) -> dict[int, str]:
    """The run of legend lines under the list: how many stars → the title they stand for."""
    legend: dict[int, str] = {}
    for line in lines[start:]:
        match = _LEGEND.match(line)
        if match is None:
            break
        legend[len(match["stars"])] = " ".join(match["title"].split())
    return legend


def read_adopted_list(pages: Sequence[PageWords]) -> AdoptedList:
    """One Journal issue's pages → the committee list it adopts. No list reads as none."""
    columns = [column for page in pages for column in column_lines(page)]
    lines = without_running_heads(columns)
    blocks, first, end = _blocks(lines)
    legend = _legend(lines, end)
    preamble = [] if first is None else lines[max(0, first - _PREAMBLE_LINES) : first]
    return AdoptedList(
        chamber=chamber_of(pages),
        day=day_of(pages),
        list_as_of=_numeric_date(preamble),
        committees=tuple(_committee(block, legend) for block in blocks),
    )


def parse_pdf_date(value: str | None) -> datetime | None:
    """A PDF date string (``D:20251031101059-07'00'``) as a UTC instant; ``None`` if it is
    not one. A date with no offset is read as UTC."""
    match = _PDF_DATE.match(value or "")
    if match is None:
        return None
    year, month, day, hour, minute, second, zulu, sign, off_hours, off_minutes = match.groups()
    try:
        stamp = datetime(
            int(year), int(month or 1), int(day or 1),
            int(hour or 0), int(minute or 0), int(second or 0),
        )  # fmt: skip
        offset = timedelta()
        if not zulu and sign:
            offset = timedelta(hours=int(off_hours), minutes=int(off_minutes or 0))
            offset = -offset if sign == "-" else offset
        # an offset past a day, or an instant before year 1 in UTC, is no date
        return stamp.replace(tzinfo=timezone(offset)).astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def document_modified_at(wire: bytes) -> datetime | None:
    """When the document says it was last modified (its ``ModDate``, else its
    ``CreationDate``): what orders a Journal's issues. ``None`` where it dates nothing, or
    is no readable PDF. Reads the metadata only, so it costs nothing beside a parse."""
    try:
        with pdfplumber.open(io.BytesIO(wire)) as pdf:
            metadata = pdf.metadata or {}
    except UNREADABLE_PDF:
        return None
    for field in ("ModDate", "CreationDate"):
        value = metadata.get(field)
        if (stamp := parse_pdf_date(value if isinstance(value, str) else None)) is not None:
            return stamp
    return None


def read_journal_list(wire: bytes) -> AdoptedList | None:
    """An archived Journal issue's bytes → the list it adopts; ``None`` where the document is
    no readable PDF (:data:`UNREADABLE_PDF`), for the caller to name."""
    try:
        return read_adopted_list(extract_pages(wire))
    except UNREADABLE_PDF:
        return None
