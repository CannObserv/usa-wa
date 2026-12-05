"""The members PDF's *Presidents of the Senate* table (#479) — pure, over word geometry.

The roster PDF closes with its officers: *Presidents of the Senate* (PDF pp. 155-156 in the
2025-06-05 revision), then *Presidents Pro Tempore of Senate*. Each session prints one entry,
two columns to a page, read left column then right::

    1909    M. E. Hay, Lt. Governor
            Spokane, Spokane County
            (Hay named governor upon the death of
             Governor Cosgrave in March 1909)
            A.S. Ruth
            Olympia, Thurston County
            (Elected President in 1909 to succeed President Hay)

A year opens a session; its line names the holder, with the title after the last comma
(``Lt. Governor``, ``President``, ``President Pro Tem``). The next line is the residence, and
a parenthetical after it is the holder's annotation, joined across wrapped lines. A further
name line in the same session is a second holder (1909, 1919), printed without a title.

**Bounded by the two tables' headings, never a page range.** The section opens at the
*Presidents of the Senate* heading and ends at the *Presidents Pro Tempore* one. A missing
end is refused whole: the section's extent would be unknown, and reading on would turn the
Pro Tem table (and anything after it) into Presidents. On each page, the running banner and
the folio (``- 149 -``) with the footer beside it are not rows. The banner is cut by its
shape, never its words: a line set across the midline, above the page's column text. Every
other line is read, so a successor, residence or annotation carried to the top of the next
column or page still belongs to the last holder (CR 1).

Report-don't-drop, as :mod:`.normalize`: what this cannot place is named in ``unparsed``.
The holder's identity, the meaning of the title, and the annotation's dates are the
pipeline's to read (``usa_wa_pipeline.conformed.presidents``); this only says what is
printed where.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from usa_wa_adapter_legislature.roster_pdf.normalize import PageWords, Word

#: Rows within this many points of each other vertically are the same physical line (the
#: by-district parser's tolerance).
_LINE_TOLERANCE = 3.0

_SECTION = re.compile(r"\bpresidents\s+of\s+the\s+senate\b", re.IGNORECASE)
_END = re.compile(r"\bpresidents\s+pro\s+tempore\b", re.IGNORECASE)
_FOLIO = re.compile(r"(?:^|\s)-\s*\d+\s*-(?:\s|$)")
_YEAR = re.compile(r"^(18|19|20)\d\d$")

#: The folio sits below this fraction of the page height: 0.966 on 2025-06-05, under the
#: last session line at 0.92.
_FOOT_BAND = 0.9

#: A gap across the midline narrower than this makes one run of the two halves: a line set
#: across the page (the running banner), not two columns. Measured on 2025-06-05: the column
#: gutter is never under 89 pt; the banner's word space is 2.4 pt.
_GUTTER = 12.0

NO_SECTION = "no Presidents of the Senate heading"
NO_END = "no Presidents Pro Tempore heading after the section"


@dataclass(frozen=True)
class PresidentRecord:
    """One holder of one session, as printed. ``order`` is 1-based within the session: a
    successor printed under the first holder is 2."""

    year: int
    order: int
    name: str
    title: str | None
    residence: str | None
    annotation: str | None
    page_number: int


@dataclass(frozen=True)
class OfficersReport:
    """The rows, plus what could not be placed."""

    records: tuple[PresidentRecord, ...]
    unparsed: tuple[str, ...]


@dataclass
class _Holder:
    year: int
    order: int
    name: str
    title: str | None
    page_number: int
    residence: str | None = None
    annotation: list[str] = field(default_factory=list)
    depth: int = 0

    def record(self) -> PresidentRecord:
        text = " ".join(self.annotation).strip()
        if text.startswith("("):
            text = text[1:]
        if text.endswith(")"):
            text = text[:-1]
        return PresidentRecord(
            year=self.year,
            order=self.order,
            name=self.name,
            title=self.title,
            residence=self.residence,
            annotation=text.strip() or None,
            page_number=self.page_number,
        )


def _lines(words: Sequence[Word]) -> list[tuple[float, list[Word]]]:
    """Group words into physical lines by ``top``, each line's words left to right."""
    grouped: list[tuple[float, list[Word]]] = []
    for word in sorted(words, key=lambda w: (w.top, w.x0)):
        if grouped and abs(word.top - grouped[-1][0]) <= _LINE_TOLERANCE:
            grouped[-1][1].append(word)
        else:
            grouped.append((word.top, [word]))
    for _, line in grouped:
        line.sort(key=lambda w: w.x0)
    return grouped


def _text(line: Sequence[Word]) -> str:
    return " ".join(w.text for w in line).strip()


def _name_and_title(text: str) -> tuple[str, str | None]:
    """``"M. E. Hay, Lt. Governor"`` → ``("M. E. Hay", "Lt. Governor")``; a line with no
    comma is a name alone."""
    name, comma, title = text.rpartition(", ")
    if not comma:
        return text.strip(), None
    return name.strip(), title.strip() or None


def _depth(text: str) -> int:
    return text.count("(") - text.count(")")


def _body(page: PageWords, *, after: float | None, before: float | None) -> list[Word]:
    """The page's words between the headings (exclusive), above the folio and its footer."""
    lines = _lines(page.words)
    # Only at the foot of the page, where the source sets it: an annotation can print the
    # same shape (``1909 - 1911 -``), and taken mid-page it would cut the rest (CR 7).
    folio = next(
        (
            top
            for top, line in lines
            if top >= page.height * _FOOT_BAND and _FOLIO.search(_text(line))
        ),
        None,
    )
    floor = before if folio is None else min(folio, before if before is not None else folio)
    words = []
    for top, line in lines:
        if after is not None and top <= after + _LINE_TOLERANCE:
            continue
        if floor is not None and top >= floor - _LINE_TOLERANCE:
            continue
        words.extend(line)
    return words


def _section(pages: Sequence[PageWords]) -> tuple[list[tuple[PageWords, list[Word]]], str | None]:
    """``([(page, body words)], refusal)``: the pages from the section heading to the next
    table's, each cut to its body."""
    start = None
    for index, page in enumerate(pages):
        heading = next(
            (top for top, line in _lines(page.words) if _SECTION.search(_text(line))), None
        )
        if heading is not None:
            start = (index, heading)
            break
    if start is None:
        return [], NO_SECTION
    out: list[tuple[PageWords, list[Word]]] = []
    first, heading = start
    for index in range(first, len(pages)):
        page = pages[index]
        end = next((top for top, line in _lines(page.words) if _END.search(_text(line))), None)
        after = heading if index == first else None
        out.append((page, _body(page, after=after, before=end)))
        if end is not None:
            return out, None
    return [], NO_END


def _across(line: Sequence[Word], middle: float) -> bool:
    """Whether the line is set across the midline as one run, not as two columns."""
    if any(w.x0 < middle < w.x1 for w in line):
        return True
    return any(a.x0 < middle <= b.x0 and b.x0 - a.x1 < _GUTTER for a, b in zip(line, line[1:]))


def _columns(
    page: PageWords, words: list[Word]
) -> tuple[list[list[tuple[float, list[Word]]]], list[str]]:
    """``(columns, stray)``: the body's lines, left column then right, and the text of each
    line set across the midline below the page's column text. One above it is the banner."""
    middle = page.width / 2
    column_words: list[Word] = []
    stray: list[str] = []
    seen_columns = False
    for _, line in _lines(words):
        if _across(line, middle):
            if seen_columns:
                stray.append(_text(line))
            continue
        seen_columns = True
        column_words.extend(line)
    left = [w for w in column_words if w.x0 < middle]
    right = [w for w in column_words if w.x0 >= middle]
    return [_lines(left), _lines(right)], stray


def parse_president_pages(pages: Sequence[PageWords]) -> OfficersReport:
    """Every holder the *Presidents of the Senate* table prints, in reading order."""
    section, refusal = _section(pages)
    if refusal is not None:
        return OfficersReport(records=(), unparsed=(refusal,))
    holders: list[_Holder] = []
    unparsed: list[str] = []
    for page, words in section:
        columns, stray = _columns(page, words)
        unparsed.extend(stray)
        for column in columns:
            for _, line in column:
                text = _text(line)
                current = holders[-1] if holders else None
                # Inside an open parenthetical a year is the clause's text (CR 5).
                if _YEAR.match(line[0].text) and (current is None or current.depth == 0):
                    name, title = _name_and_title(_text(line[1:]))
                    holders.append(_Holder(int(line[0].text), 1, name, title, page.page_number))
                elif current is None:
                    unparsed.append(text)
                # A parenthetical is the annotation, after a residence line or not (CR 6).
                elif current.depth > 0 or text.startswith("("):
                    current.annotation.append(text)
                    current.depth = max(0, current.depth + _depth(text))
                elif current.residence is None and not current.annotation:
                    current.residence = text
                else:
                    name, title = _name_and_title(text)
                    holders.append(
                        _Holder(current.year, current.order + 1, name, title, page.page_number)
                    )
    return OfficersReport(records=tuple(h.record() for h in holders), unparsed=tuple(unparsed))
