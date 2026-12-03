"""A day-one Journal's adopted committee list (#675): read by shape, from word geometry."""

from __future__ import annotations

from datetime import UTC, date, datetime

from usa_wa_adapter_legislature.leg_documents.journal_officers import (
    PROBLEM_ENTRY_UNREADABLE,
    PROBLEM_LINE_UNPLACED,
    PROBLEM_SIZE_MISMATCH,
    AdoptedEntry,
    column_lines,
    document_modified_at,
    parse_pdf_date,
    read_adopted_list,
    read_journal_list,
    without_running_heads,
)
from usa_wa_adapter_legislature.roster_pdf.normalize import PageWords, Word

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


def _filler(number: int, chamber: str = "SENATE") -> PageWords:
    """A page of prose under the journal's running head."""
    return _page(
        number,
        heads=(f"{number} JOURNAL OF THE {chamber}",),
        left=(f"Prose on page {number}, left.",),
        right=(f"Prose on page {number}, right.",),
    )


_FIRST = _page(
    1,
    heads=("JOURNAL OF THE SENATE 1", "FIRST DAY, JANUARY 13, 2025"),
    left=("NOON SESSION", "Senate Chamber, Olympia", "Monday, January 13, 2025"),
)

_SENATE_LIST = (
    "committee assignments were adopted:",
    "Standing Committees as of 01/13/2025",
    "Early Learning & K-12 Education (5) -- Wellman, Chair;",
    "Nobles, Vice Chair, K-12; Wilson, C., Vice Chair, Early",
    "Learning; *Harris; Cortes",
    "Rules (4) -- Heck, Chair; Conway, Vice",
    "Chair; *Braun; Wilson, J.",
    "Transportation (3) -- Liias, Chair; *King; ****Goehner",
    "* Ranking Member",
    "**** Asst. Ranking Member",
    "The Lt. Governor is a voting member of the Rules Committee.",
)


def _senate(list_lines: tuple[str, ...] = _SENATE_LIST) -> list[PageWords]:
    return [
        _FIRST,
        _filler(2),
        _filler(3),
        _page(4, heads=("4 JOURNAL OF THE SENATE",), right=list_lines),
    ]


def test_columns_read_left_then_right_never_across_the_gutter():
    page = _page(2, left=("first left", "second left"), right=("first right",))
    assert column_lines(page) == (["first left", "second left"], ["first right"])


def test_the_chamber_and_the_day_are_the_documents_own():
    adopted = read_adopted_list(_senate())
    assert adopted.chamber == "Senate"
    assert adopted.day == date(2025, 1, 13)
    assert adopted.list_as_of == date(2025, 1, 13)


def test_a_house_journal_reads_as_the_house():
    pages = [
        _page(1, heads=("FIRST DAY, JANUARY 13, 2025 1",), left=("House Chamber, Olympia",)),
        _filler(2, "HOUSE"),
        _filler(3, "HOUSE"),
        _filler(4, "HOUSE"),
    ]
    adopted = read_adopted_list(pages)
    assert (adopted.chamber, adopted.day, adopted.committees) == ("House", date(2025, 1, 13), ())


def test_each_committee_is_its_name_its_printed_size_and_its_entries():
    adopted = read_adopted_list(_senate())
    assert [(c.name, c.size, len(c.entries), c.problem) for c in adopted.committees] == [
        ("Early Learning & K-12 Education", 5, 5, None),
        ("Rules", 4, 4, None),
        ("Transportation", 3, 3, None),
    ]


def test_an_entry_is_a_surname_its_printed_initials_and_its_title():
    education = read_adopted_list(_senate()).committees[0]
    assert education.entries == (
        AdoptedEntry(printed="Wellman", surname="Wellman", initials=None, position="Chair"),
        AdoptedEntry(
            printed="Nobles", surname="Nobles", initials=None, position="Vice Chair, K-12"
        ),
        # an entry wrapped across a line is one entry
        AdoptedEntry(
            printed="Wilson, C.",
            surname="Wilson",
            initials="C",
            position="Vice Chair, Early Learning",
        ),
        # a starred entry takes its title from the legend under the list
        AdoptedEntry(printed="Harris", surname="Harris", initials=None, position="Ranking Member"),
        AdoptedEntry(printed="Cortes", surname="Cortes", initials=None, position=None),
    )


def test_a_legend_is_read_by_its_stars_never_by_its_text():
    transportation = read_adopted_list(_senate()).committees[2]
    assert [(e.surname, e.position) for e in transportation.entries] == [
        ("Liias", "Chair"),
        ("King", "Ranking Member"),
        ("Goehner", "Asst. Ranking Member"),
    ]


def test_a_plain_member_with_initials_has_no_title():
    rules = read_adopted_list(_senate()).committees[1]
    assert rules.entries[-1] == AdoptedEntry(
        printed="Wilson, J.", surname="Wilson", initials="J", position=None
    )


def test_a_party_tag_is_no_part_of_a_name_or_a_title():
    lines = (
        "Environment & Energy (4) -- Doglio, Chair (D); Hunt, V,",
        "Vice Chair (D); *Dye; Hunt, V",
        "* Ranking Minority Member",
    )
    (committee,) = read_adopted_list(_senate(lines)).committees
    assert [(e.printed, e.initials, e.position) for e in committee.entries] == [
        ("Doglio", None, "Chair"),
        ("Hunt, V", "V", "Vice Chair"),
        ("Dye", None, "Ranking Minority Member"),
        ("Hunt, V", "V", None),
    ]


def test_a_committee_head_alone_on_its_line_opens_the_block():
    lines = (
        "Technology, Economic Development, & Veterans (2) --",
        "Ryu, Chair (D); Waters",
    )
    (committee,) = read_adopted_list(_senate(lines)).committees
    assert committee.name == "Technology, Economic Development, & Veterans"
    assert [e.surname for e in committee.entries] == ["Ryu", "Waters"]


def test_a_star_with_no_legend_is_named_never_guessed():
    lines = ("Housing (2) -- Bateman, Chair; *Goehner",)
    (committee,) = read_adopted_list(_senate(lines)).committees
    assert committee.entries[1] == AdoptedEntry(
        printed="Goehner", surname="Goehner", initials=None, position="*"
    )


def test_a_block_that_misses_its_printed_size_is_refused_whole():
    lines = ("Housing (3) -- Bateman, Chair; *Goehner", "* Ranking Member")
    (committee,) = read_adopted_list(_senate(lines)).committees
    assert (committee.name, committee.size, committee.entries, committee.problem) == (
        "Housing",
        3,
        (),
        PROBLEM_SIZE_MISMATCH,
    )


def test_an_entry_that_is_no_name_refuses_its_block():
    lines = ("Housing (2) -- Bateman, Chair; 5 yeas 2 nays", "* Ranking Member")
    (committee,) = read_adopted_list(_senate(lines)).committees
    assert (committee.entries, committee.problem) == ((), PROBLEM_ENTRY_UNREADABLE)


def test_a_block_ends_at_its_printed_size_with_no_legend_to_close_it():
    lines = (
        "Housing (2) -- Bateman, Chair; Gildon",
        "The Senate advanced to the fourth order of business.",
    )
    (committee,) = read_adopted_list(_senate(lines)).committees
    assert [e.surname for e in committee.entries] == ["Bateman", "Gildon"]


def test_running_heads_are_dropped_by_recurrence_never_by_their_text():
    pages = [
        ["9 JOURNAL OF THE", "prose a"],
        ["JOURNAL OF", "FIRST DAY, JANUARY 13, 2025", "prose b"],
        ["10 JOURNAL OF THE", "prose c"],
        ["JOURNAL OF", "FIRST DAY, JANUARY 13, 2025", "prose d"],
        ["12 JOURNAL OF THE", "prose e"],
        ["JOURNAL OF", "FIRST DAY, JANUARY 13, 2025", "prose f"],
    ]
    assert without_running_heads(pages) == [f"prose {c}" for c in "abcdef"]


def test_a_list_broken_across_a_page_reads_through_the_running_heads():
    """`sj_25_001`'s first two issues break the list across pages 24-25 (#675)."""
    heads = ("JOURNAL OF THE SENATE", "FIRST DAY, JANUARY 13, 2025")
    pages = [
        _FIRST,
        _page(2, heads=heads),
        _page(3, heads=heads),
        _page(4, heads=heads, right=_SENATE_LIST[:4]),
        _page(5, heads=heads, left=_SENATE_LIST[4:]),
    ]
    adopted = read_adopted_list(pages)
    assert [(c.name, len(c.entries), c.problem) for c in adopted.committees] == [
        ("Early Learning & K-12 Education", 5, None),
        ("Rules", 4, None),
        ("Transportation", 3, None),
    ]


def test_a_document_with_no_list_reads_empty():
    adopted = read_adopted_list([_FIRST, _filler(2), _filler(3), _filler(4)])
    assert (adopted.committees, adopted.list_as_of) == ((), None)


def test_an_unreadable_chamber_or_day_is_none_never_a_guess():
    adopted = read_adopted_list([_page(1, left=("Minutes of a meeting",))])
    assert (adopted.chamber, adopted.day) == (None, None)


def test_a_pdf_date_is_read_with_its_offset():
    assert parse_pdf_date("D:20251031101059-07'00'") == datetime(
        2025, 10, 31, 17, 10, 59, tzinfo=UTC
    )
    assert parse_pdf_date("D:20250114165547Z") == datetime(2025, 1, 14, 16, 55, 47, tzinfo=UTC)
    assert parse_pdf_date("D:20250114") == datetime(2025, 1, 14, tzinfo=UTC)
    assert parse_pdf_date("yesterday") is None
    assert parse_pdf_date(None) is None


def test_a_pdf_date_out_of_range_dates_nothing():
    """A document we did not write may say anything: never a raise in the nightly."""
    assert parse_pdf_date("D:20250113101059+99'00'") is None
    assert parse_pdf_date("D:00010101000000+05'00'") is None
    assert parse_pdf_date("D:20251399") is None


def _pdf(info: str) -> bytes:
    """A one-page PDF with the given Info dictionary body."""
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>",
        f"<< {info} >>",
    ]
    body, offsets = "%PDF-1.4\n", []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n{obj}\nendobj\n"
    xref = len(body)
    body += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    body += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    body += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 4 0 R >>\n"
    body += f"startxref\n{xref}\n%%EOF\n"
    return body.encode("ascii")


def test_a_documents_modification_date_is_its_own_evidence():
    wire = _pdf("/CreationDate (D:20250814094922-08'00') /ModDate (D:20251031101059-07'00')")
    assert document_modified_at(wire) == datetime(2025, 10, 31, 17, 10, 59, tzinfo=UTC)


def test_a_document_with_no_modification_date_falls_back_to_its_creation():
    wire = _pdf("/CreationDate (D:20250120084716-08'00')")
    assert document_modified_at(wire) == datetime(2025, 1, 20, 16, 47, 16, tzinfo=UTC)


def test_a_document_that_dates_nothing_says_so():
    assert document_modified_at(_pdf("/Producer (nobody)")) is None


_BROKEN = b"%PDF-1.4\ngarbage"


def test_a_document_nothing_can_open_dates_nothing():
    assert document_modified_at(_BROKEN) is None


def test_a_document_nothing_can_open_reads_as_none_never_a_raise():
    assert read_journal_list(_BROKEN) is None


def test_a_readable_document_with_no_list_reads_empty():
    adopted = read_journal_list(_pdf("/Producer (nobody)"))
    assert adopted is not None and adopted.committees == ()


def test_the_list_is_one_run_of_blocks_and_a_later_head_shape_is_none_of_it():
    """A line shaped like a block after the list (a bill, a vote) is not a committee, and
    the legend is still the one under the list (#675 CR 5)."""
    lines = (*_SENATE_LIST, "Senate Bill No. 5001 (1) -- by Senator Liias")
    adopted = read_adopted_list(_senate(lines))
    assert [c.name for c in adopted.committees] == [
        "Early Learning & K-12 Education",
        "Rules",
        "Transportation",
    ]
    assert adopted.committees[2].entries[2].position == "Asst. Ranking Member"


def test_a_head_shape_after_prose_past_the_list_is_none_of_it():
    lines = (
        "Housing (2) -- Bateman, Chair; *Gildon",
        "* Ranking Member",
        "The Senate advanced to the fourth order of business.",
        "On motion, the Senate adjourned.",
        "Roll Call (2) -- Yeas; Nays",
    )
    (committee,) = read_adopted_list(_senate(lines)).committees
    assert committee.name == "Housing"


def test_a_line_in_no_block_refuses_both_blocks_beside_it():
    """A wrapped committee name, or a wrapped last title: which block owns the line is never
    guessed, so neither publishes, and the list reads on past it (#675 CR 6)."""
    lines = (
        "Rules (2) -- Heck, Chair; *Braun",
        "Housing (2) -- Bateman, Chair; Cole, Vice Chair, Capital",
        "Budget",
        "Infrastructure (2) -- Liias, Chair; King",
        "Transportation (2) -- King, Chair; *Hawkins",
        "* Ranking Member",
    )
    adopted = read_adopted_list(_senate(lines))
    assert [(c.name, c.problem) for c in adopted.committees] == [
        ("Rules", None),
        ("Housing", PROBLEM_LINE_UNPLACED),
        ("Infrastructure", PROBLEM_LINE_UNPLACED),
        ("Transportation", None),
    ]
    assert adopted.committees[3].entries[1].position == "Ranking Member"


def test_a_line_between_the_last_block_and_the_legend_refuses_the_block():
    lines = (
        "Rules (2) -- Heck, Chair; *Braun",
        "Housing (2) -- Bateman, Chair; Cole, Vice Chair, Capital",
        "Budget",
        "* Ranking Member",
    )
    adopted = read_adopted_list(_senate(lines))
    assert [(c.name, c.problem) for c in adopted.committees] == [
        ("Rules", None),
        ("Housing", PROBLEM_LINE_UNPLACED),
    ]
    assert adopted.committees[0].entries[1].position == "Ranking Member"
