"""The members PDF's *Presidents of the Senate* table (#479) — pure, over word geometry.

The fixture is the source's own officers pages (PDF pages 155-157, revision 2025-06-05),
font-subset for size: two columns of sessions, two holders in one session (1909, 1919), a
wrapped annotation, the title printed after the name, a running banner and footer on every
page, and the *Presidents Pro Tempore* table that follows, which is not this parser's.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from usa_wa_adapter_legislature.roster_pdf.extraction import extract_pages
from usa_wa_adapter_legislature.roster_pdf.normalize import PageWords, Word
from usa_wa_adapter_legislature.roster_pdf.officers import (
    PresidentRecord,
    parse_president_pages,
)

FIXTURE = Path(__file__).parent / "fixtures" / "roster_pdf_officers.pdf"


@pytest.fixture(scope="module")
def report():
    return parse_president_pages(extract_pages(FIXTURE.read_bytes()))


def _by(report, year: int) -> list[PresidentRecord]:
    return [r for r in report.records if r.year == year]


def test_every_session_1889_to_2025_once_but_the_two_vacancies(report) -> None:
    """69 sessions, 71 rows: 1909 and 1919 each print a successor under the first holder."""
    years = [r.year for r in report.records]
    assert sorted(set(years)) == list(range(1889, 2026, 2))
    assert len(report.records) == 71
    assert {y for y in years if years.count(y) > 1} == {1909, 1919}
    assert report.unparsed == ()


def test_a_row_splits_name_title_and_residence(report) -> None:
    (first,) = _by(report, 1889)
    assert first == PresidentRecord(
        year=1889,
        order=1,
        name="Charles E. Laughton",
        title="Lt. Governor",
        residence="Conconully, Okanogan County",
        annotation=None,
        page_number=1,
    )
    (last,) = _by(report, 2025)
    assert (last.name, last.title, last.residence) == (
        "Denny Heck",
        "Lt. Governor",
        "Olympia, Thurston County",
    )


def test_the_title_is_whatever_follows_the_name(report) -> None:
    """The Lt. Governor's office, or the Senate's own: a President it elected, or a Pro Tem."""
    assert [(r.name, r.title) for r in _by(report, 1903)] == [("Dr. John James Smith", "President")]
    assert [(r.name, r.title) for r in _by(report, 1911)] == [
        ("W. H. Paulhamus", "President Pro Tem")
    ]


def test_a_successor_is_the_sessions_second_row(report) -> None:
    hay, ruth = _by(report, 1909)
    assert (hay.order, hay.name, hay.annotation) == (
        1,
        "M. E. Hay",
        "Hay named governor upon the death of Governor Cosgrave in March 1909",
    )
    assert (ruth.order, ruth.name, ruth.title, ruth.residence, ruth.annotation) == (
        2,
        "A.S. Ruth",
        None,
        "Olympia, Thurston County",
        "Elected President in 1909 to succeed President Hay",
    )


def test_a_wrapped_annotation_is_joined(report) -> None:
    hart, carlyon = _by(report, 1919)
    assert hart.annotation == (
        "Resigned; named governor upon the death of Governor Lister in February 1919"
    )
    assert carlyon.annotation == (
        "Appointed Acting President February 2, 1919; Elected President of the Senate "
        "March 20, 1920"
    )


def test_both_columns_and_both_pages_are_read(report) -> None:
    assert [r.page_number for r in _by(report, 1957)] == [1]
    assert [r.page_number for r in _by(report, 1959)] == [2]
    assert [r.name for r in _by(report, 1991)] == ["Joel M. Pritchard"]
    assert [r.name for r in _by(report, 1993)] == ["Joel M. Pritchard"]


def test_the_pro_tempore_table_and_the_running_text_are_not_rows(report) -> None:
    names = {r.name for r in report.records}
    assert "W. J. Parkinson" not in names  # the 1889 Pro Tem, on the next table
    assert not any("OFFICERS" in n or "Edition" in n or "Legislature" in n for n in names)


def _page(number: int, lines: list[tuple[float, list[tuple[float, str]]]]) -> PageWords:
    words = [
        Word(text=text, x0=x0, x1=x0 + 5 * len(text), top=top)
        for top, row in lines
        for x0, text in row
    ]
    return PageWords(page_number=number, width=612.0, height=792.0, words=words)


def test_no_section_heading_parses_nothing_and_says_so() -> None:
    page = _page(1, [(94, [(90, "1889"), (122, "Charles"), (166, "Laughton")])])
    report = parse_president_pages([page])
    assert report.records == ()
    assert report.unparsed == ("no Presidents of the Senate heading",)


def test_a_section_with_no_end_heading_is_refused_whole() -> None:
    """Without the next table's heading the section's end is unknown: parsing on would
    read every later page as Presidents."""
    page = _page(
        1,
        [
            (80, [(264, "Presidents"), (311, "of"), (322, "the"), (337, "Senate")]),
            (94, [(90, "1889"), (122, "Charles"), (166, "Laughton")]),
        ],
    )
    report = parse_president_pages([page])
    assert report.records == ()
    assert report.unparsed == ("no Presidents Pro Tempore heading after the section",)


def test_only_the_section_is_read() -> None:
    """A page before the heading (the members by district) and the lines after the next
    table's heading are not this table's."""
    before = _page(1, [(94, [(90, "1887"), (122, "Someone"), (166, "Else")])])
    page = _page(
        2,
        [
            (80, [(264, "Presidents"), (311, "of"), (322, "the"), (337, "Senate")]),
            (
                94,
                [
                    (90, "1889"),
                    (122, "Charles"),
                    (166, "Laughton,"),
                    (209, "Lt."),
                    (223, "Governor"),
                ],
            ),
            (105, [(122, "Conconully,"), (173, "Okanogan"), (217, "County")]),
            (300, [(242, "Presidents"), (289, "Pro"), (307, "Tempore")]),
            (320, [(90, "1889"), (122, "W."), (136, "J."), (145, "Parkinson")]),
        ],
    )
    report = parse_president_pages([before, page])
    assert [(r.year, r.name, r.title, r.residence, r.page_number) for r in report.records] == [
        (1889, "Charles Laughton", "Lt. Governor", "Conconully, Okanogan County", 2)
    ]
    assert report.unparsed == ()


HEADING = (80, [(264, "Presidents"), (311, "of"), (322, "the"), (337, "Senate")])
END = (700, [(90, "Presidents"), (140, "Pro"), (160, "Tempore")])
#: The running banner, centred across the midline (306), as the source sets it.
BANNER = (57, [(250, "OFFICERS"), (300, "OF"), (313, "THE"), (332, "SENATE")])


def test_a_successor_carried_to_the_next_page_is_still_the_sessions_second_row() -> None:
    """CR 1: lines at the top of a column before its first year continue the last holder —
    only the banner, centred across the midline, is cut."""
    first = _page(
        1,
        [
            HEADING,
            (
                94,
                [
                    (90, "1909"),
                    (122, "M."),
                    (136, "E."),
                    (150, "Hay,"),
                    (175, "Lt."),
                    (192, "Governor"),
                ],
            ),
            (105, [(122, "Spokane,"), (165, "Spokane"), (205, "County")]),
        ],
    )
    second = _page(
        2,
        [
            BANNER,
            (79, [(122, "A.S."), (146, "Ruth")]),
            (90, [(122, "Olympia,"), (165, "Thurston"), (210, "County")]),
            (112, [(90, "1911"), (122, "W."), (136, "H."), (150, "Paulhamus")]),
            END,
        ],
    )
    report = parse_president_pages([first, second])
    assert [(r.year, r.order, r.name, r.residence) for r in report.records] == [
        (1909, 1, "M. E. Hay", "Spokane, Spokane County"),
        (1909, 2, "A.S. Ruth", "Olympia, Thurston County"),
        (1911, 1, "W. H. Paulhamus", None),
    ]
    assert report.unparsed == ()


def test_a_line_before_any_session_is_reported_not_dropped() -> None:
    page = _page(
        1,
        [
            HEADING,
            (94, [(122, "Stray"), (150, "Line")]),
            (105, [(90, "1889"), (122, "Charles"), (166, "Laughton")]),
            END,
        ],
    )
    report = parse_president_pages([page])
    assert [r.name for r in report.records] == ["Charles Laughton"]
    assert report.unparsed == ("Stray Line",)


def test_a_line_across_the_midline_below_the_columns_is_reported() -> None:
    page = _page(
        1,
        [
            HEADING,
            (105, [(90, "1889"), (122, "Charles"), (166, "Laughton")]),
            (300, [(280, "SOMETHING"), (330, "CENTRED")]),
            END,
        ],
    )
    report = parse_president_pages([page])
    assert report.unparsed == ("SOMETHING CENTRED",)


def test_a_wrapped_annotation_line_opening_on_a_year_stays_in_the_annotation() -> None:
    """CR 5: inside an open parenthetical, a year is the clause's text, not a session."""
    page = _page(
        1,
        [
            HEADING,
            (94, [(90, "1909"), (122, "M."), (136, "E."), (150, "Hay")]),
            (105, [(122, "Spokane")]),
            (116, [(122, "(Named"), (160, "governor"), (205, "in")]),
            (127, [(90, "1909"), (122, "March)")]),
            END,
        ],
    )
    report = parse_president_pages([page])
    assert [(r.year, r.name, r.annotation) for r in report.records] == [
        (1909, "M. E. Hay", "Named governor in 1909 March")
    ]


def test_an_annotation_with_no_residence_before_it_is_still_the_annotation() -> None:
    """CR 6: a parenthetical straight after the name line is the annotation, wrapped or not."""
    page = _page(
        1,
        [
            HEADING,
            (94, [(90, "1909"), (122, "M."), (136, "E."), (150, "Hay")]),
            (105, [(122, "(Named"), (160, "governor")]),
            (116, [(122, "in"), (135, "March)")]),
            END,
        ],
    )
    report = parse_president_pages([page])
    assert [(r.name, r.residence, r.annotation) for r in report.records] == [
        ("M. E. Hay", None, "Named governor in March")
    ]


def test_a_folio_shape_mid_page_does_not_cut_the_page() -> None:
    """CR 7: the folio is looked for at the foot of the page, where the source sets it."""
    page = _page(
        1,
        [
            HEADING,
            (94, [(90, "1909"), (122, "M."), (136, "E."), (150, "Hay")]),
            (105, [(122, "Spokane")]),
            (
                116,
                [
                    (122, "(Served"),
                    (160, "1909"),
                    (185, "-"),
                    (190, "1911"),
                    (215, "-"),
                    (222, "resigned)"),
                ],
            ),
            (140, [(90, "1911"), (122, "W."), (136, "H."), (150, "Paulhamus")]),
            (700, [(90, "Presidents"), (140, "Pro"), (160, "Tempore")]),
            (765, [(290, "-"), (296, "155"), (316, "-")]),
        ],
    )
    report = parse_president_pages([page])
    assert [r.name for r in report.records] == ["M. E. Hay", "W. H. Paulhamus"]
    assert report.unparsed == ()
