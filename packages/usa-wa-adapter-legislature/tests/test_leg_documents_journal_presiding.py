"""A day-one Senate Journal's presiding President (#695) — pure, over word geometry.

The fixture is the source's own pages, cut from the archived ``legjournal:sj_25_001``
(``d7e025565c75``, the issue modified 2025-09-10) and font-subset for size: pages 1-3 (the
opening, under the running heads), page 52 (the closing signature) and page 58 (the index,
whose ``PRESIDENT OF THE SENATE`` heading is no signature). No request made: it is the
archived bytes.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from usa_wa_adapter_legislature.leg_documents.journal_presiding import (
    PROBLEM_NAME_CONFLICT,
    PROBLEM_NO_OPENING,
    PROBLEM_UNSIGNED,
    PROBLEM_UNTITLED,
    PresidingReading,
    read_journal_presiding,
    read_presiding,
)
from usa_wa_adapter_legislature.roster_pdf.normalize import PageWords, Word

FIXTURE = Path(__file__).parent / "fixtures" / "journal_sj_25_001_presiding.pdf"

_WIDTH = 612.0
_LEFT, _RIGHT = 54.0, 320.0


def _words(text: str, x: float, top: float) -> list[Word]:
    """One printed line as words, four points a character."""
    words = []
    for token in text.split():
        words.append(Word(text=token, x0=x, x1=x + 4 * len(token), top=top))
        x += 4 * len(token) + 4
    return words


def _page(
    number: int, *, heads: tuple[str, ...] = (), left: tuple[str, ...] = (), right=()
) -> PageWords:
    """A two-column page: running heads at the top, then each column's lines."""
    words: list[Word] = []
    for row, text in enumerate(heads):
        words += _words(text, _LEFT, 36.0 + 10 * row)
    for start, lines in ((_LEFT, left), (_RIGHT, right)):
        for row, text in enumerate(lines):
            words += _words(text, start, 60.0 + 10 * row)
    return PageWords(page_number=number, width=_WIDTH, height=792.0, words=words)


def _first(*opening: str) -> PageWords:
    return _page(
        1,
        heads=("JOURNAL OF THE SENATE 1", "FIRST DAY, JANUARY 11, 2027"),
        left=("NOON SESSION", "Senate Chamber, Olympia", "Monday, January 11, 2027", *opening),
        right=("The invocation was offered.",),
    )


def _filler(number: int, *, right: tuple[str, ...] = ()) -> PageWords:
    return _page(
        number,
        heads=(f"{number} JOURNAL OF THE SENATE",),
        left=(f"Prose on page {number}.",),
        right=right or (f"More prose on page {number}.",),
    )


_OPENING = (
    "At 12 o'clock, noon, the Senate assembled at the",
    "State Capitol. Lieutenant Governor Denny",
    "Heck, President of the Senate, called the",
    "Senate to order.",
)
_SIGNED = ("DENNY HECK, President of the Senate", "SARAH BANNISTER, Secretary of the Senate")


def _journal(*opening: str, signed: tuple[str, ...] = _SIGNED) -> list[PageWords]:
    return [_first(*opening), _filler(2), _filler(3), _filler(4, right=signed)]


def test_the_presiding_president_is_read_from_the_opening_and_its_signature() -> None:
    assert read_presiding(_journal(*_OPENING)) == PresidingReading(
        chamber="Senate",
        day=date(2027, 1, 11),
        printed_name="Denny Heck",
        title="Lieutenant Governor",
        signed_name="DENNY HECK",
        problem=None,
    )


def test_an_abbreviated_title_is_kept_whole() -> None:
    """``Lt.`` ends in a stop, as a sentence does; a short token is an abbreviation."""
    reading = read_presiding(
        _journal("State Capitol. Lt. Governor Denny Heck,", "President of the Senate, called")
    )
    assert (reading.title, reading.printed_name) == ("Lt. Governor", "Denny Heck")


def test_an_initial_in_the_name_is_the_names() -> None:
    reading = read_presiding(
        _journal(
            "State Capitol. Lieutenant Governor John",
            "A. Cherberg, President of the Senate, called",
            signed=("JOHN A. CHERBERG, President of the Senate",),
        )
    )
    assert (reading.title, reading.printed_name) == ("Lieutenant Governor", "John A. Cherberg")
    assert reading.problem is None


def test_no_president_presiding_reads_none_never_a_guess() -> None:
    """A Pro Tem opening the session prints no ``…, President of the Senate,``."""
    reading = read_presiding(
        _journal("State Capitol. President Pro Tempore Jane", "Roe called the Senate to order.")
    )
    assert reading.problem == PROBLEM_NO_OPENING
    assert reading.printed_name is None
    assert reading.chamber == "Senate"


def test_an_unsigned_journal_is_refused() -> None:
    """The signature is the name's other sighting: without it the opening's name has no
    edge, so it is never split from the title by guess."""
    reading = read_presiding(_journal(*_OPENING, signed=("Prose.",)))
    assert reading.problem == PROBLEM_UNSIGNED
    assert reading.printed_name is None


def test_an_opening_and_a_signature_that_disagree_are_refused() -> None:
    reading = read_presiding(_journal(*_OPENING, signed=("CYRUS HABIB, President of the Senate",)))
    assert reading.problem == PROBLEM_NAME_CONFLICT
    assert reading.signed_name == "CYRUS HABIB"
    assert reading.printed_name is None


def test_a_name_with_no_title_before_it_is_refused() -> None:
    reading = read_presiding(_journal("Capitol. Denny Heck, President of the", "Senate, called"))
    assert reading.problem == PROBLEM_UNTITLED


def test_an_index_heading_is_no_signature() -> None:
    """The closing index prints ``PRESIDENT OF THE SENATE`` as a heading, with no name."""
    reading = read_presiding(
        _journal(*_OPENING, signed=("Reading ... 41 PRESIDENT OF THE SENATE",))
    )
    assert reading.problem == PROBLEM_UNSIGNED


def test_the_last_signature_in_the_document_stands() -> None:
    """The signature closes the Journal: an earlier page's mention of the office is prose."""
    pages = _journal(*_OPENING)
    pages.insert(1, _filler(9, right=("ROE, President of the Senate",)))
    assert read_presiding(pages).signed_name == "DENNY HECK"


@pytest.fixture(scope="module")
def archived() -> PresidingReading | None:
    return read_journal_presiding(FIXTURE.read_bytes())


def test_the_archived_2025_day_one_reads_heck(archived) -> None:
    """Page 1 wraps the office across two lines of its left column; page 52 signs it; page
    58's index heading is passed over on the way back."""
    assert archived == PresidingReading(
        chamber="Senate",
        day=date(2025, 1, 13),
        printed_name="Denny Heck",
        title="Lieutenant Governor",
        signed_name="DENNY HECK",
        problem=None,
    )


def test_no_readable_pdf_reads_none() -> None:
    assert read_journal_presiding(b"not a pdf") is None
