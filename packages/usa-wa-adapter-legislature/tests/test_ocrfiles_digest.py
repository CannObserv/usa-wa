"""The digest parser (#761): a title's or chapter's caption, then its (ordinal, cite, caption) rows.

Audit findings 4, 7, 8 and 10: a chapter file is the chapter's digest, a title file the title's;
69.50 carries article headings and a notes block; the WAC digest ends in a block of dispositions.
"""

from __future__ import annotations

import pytest
from ocrfiles_fakes import formerly_codified, ocr_url, ocr_wire

from usa_wa_adapter_legislature.ocrfiles.digest import (
    RETIRED_FORMERLY_CODIFIED,
    DigestRow,
    parse_digest,
)
from usa_wa_adapter_legislature.ocrfiles.listing import parse_listing, title_contents


def test_15_140_reads_its_caption_and_13_sections_in_order():
    digest = parse_digest(ocr_wire("rcw_chapter_15_140_file"), "RCW")
    assert digest.cite == "15.140"
    assert digest.caption == "HEMP PRODUCTION"
    assert len(digest.current) == 13
    assert digest.current[0] == DigestRow(1, "15.140.010", "Intent.", None)
    assert digest.current[2].caption == "Agricultural commodity program—Rule-making authority."
    assert digest.current[-1] == DigestRow(13, "15.140.900", "Effective date—2019 c 158.", None)
    assert digest.readable


def test_69_50_keeps_legal_order_and_takes_articles_and_notes_as_structure():
    digest = parse_digest(ocr_wire("rcw_chapter_69_50_file"), "RCW")
    assert digest.cite == "69.50"
    assert digest.caption == "UNIFORM CONTROLLED SUBSTANCES ACT"
    cites = [r.cite for r in digest.current]
    assert len(cites) == 133
    assert cites.index("69.50.401") < cites.index("69.50.4011") < cites.index("69.50.402")
    assert [r.ordinal for r in digest.current] == list(range(1, 134))
    assert digest.headings[0] == "ARTICLE I—DEFINITIONS"
    assert len(digest.headings) == 6
    assert digest.retired == ()
    assert digest.unread == ()


def test_the_wac_digest_stops_its_current_list_at_the_dispositions_block():
    digest = parse_digest(ocr_wire("wac_chapter_314_55_file"), "WAC")
    assert digest.cite == "314-55"
    assert digest.caption == ("CANNABIS LICENSES, APPLICATION PROCESS, REQUIREMENTS, AND REPORTING")
    assert len(digest.current) == 85
    assert digest.current[0] == DigestRow(
        1, "314-55-005", "What is the purpose of this chapter?", None
    )
    assert len(digest.retired) == 8
    first = digest.retired[0]
    assert first.cite == "314-55-081"
    assert first.retired == RETIRED_FORMERLY_CODIFIED
    assert first.caption.startswith("Who can apply for a marijuana retailer license? [Statutory")
    assert "Repealed by WSR 18-22-055" in first.caption
    # Ordinals continue past the current list: each row keeps its place in the digest.
    assert first.ordinal == 86
    assert "314-55-081" not in {r.cite for r in digest.current}


def test_a_digest_of_dispositions_alone_lists_nothing_current():
    """A WAC chapter whose every section left has no list before its dispositions: its first
    table is the block, and repealed rules must not read as current."""
    wire = ocr_wire("wac_chapter_314_55_file").replace(b"<h3>WAC Sections</h3><table", b"<cut", 1)
    start = wire.index(b"<cut")
    wire = wire[:start] + wire[wire.index(b"</table>", start) + len(b"</table>") :]
    digest = parse_digest(wire, "WAC")
    assert digest.current == ()
    assert [r.retired for r in digest.retired] == [RETIRED_FORMERLY_CODIFIED] * 8
    assert digest.unread == ()


def test_a_title_digest_of_dispositions_alone_lists_no_current_chapter():
    wire = (
        b"<html><body><h3><!-- field: Citations -->Title 12 WAC<!-- field: --></h3>"
        b"<h3><!-- field: CaptionsTitles -->AERONAUTICS<!-- field: --></h3>"
        b"<div>Disposition of chapters\r\n formerly codified in this title</div>"
        b"<table><tr><td>12-12</td><td>Rules. Repealed by WSR 96-17-018.</td></tr>"
        b"<tr><td>12:16</td><td>Odd.</td></tr></table></body></html>"
    )
    digest = parse_digest(wire, "WAC")
    assert digest.current == ()
    assert [r.cite for r in digest.retired] == ["12-12"]
    assert digest.unread == ()
    assert digest.unread_after_list == ("12:16 Odd.",)


@pytest.mark.parametrize(
    "above",
    [
        "DISPOSITION OF PROPERTY (Formerly codified as chapter 12-08 WAC) WAC Sections",
        "For disposition of sections formerly codified in this chapter, see chapter 12-20 WAC. "
        "WAC Sections",
        "Disposition of surplus. Sections formerly codified elsewhere: WAC Sections",
    ],
)
def test_a_caption_or_note_above_the_list_does_not_start_the_dispositions(above):
    """Only a heading that ends right above its table does: else a chapter's whole current list
    would read as formerly codified, and nothing would warn."""
    wire = (
        "<html><body><h3><!-- field: Citations -->Chapter 12-12 WAC<!-- field: --></h3>"
        f"<div>{above}</div><table><tr><td>12-12-010</td><td>Purpose.</td></tr></table>"
        "</body></html>"
    ).encode()
    assert [r.cite for r in parse_digest(wire, "WAC").current] == ["12-12-010"]


def _title_98(body: str, number: str = "98") -> bytes:
    return (
        f"<html><body><h3><!-- field: Citations -->Title {number} WAC<!-- field: --></h3>"
        f"<h3><!-- field: CaptionsTitles -->CEMETERY BOARD<!-- field: --></h3>{body}</body></html>"
    ).encode()


def test_a_title_digest_says_which_chapters_were_formerly_codified():
    """Each under a heading of its own, printed two ways (all 2,457 in the WAC, 2026-12-24)."""
    end = formerly_codified(["Chapter 98-08", "Chapter 98-11 WAC", "CHAPTER 98-12"])
    digest = parse_digest(
        _title_98("<table><tr><td>98-70</td><td>Fees.</td></tr></table>" + end), "WAC"
    )
    assert digest.formerly_codified == ("98-08", "98-11", "98-12")
    assert [r.cite for r in digest.current] == ["98-70"]
    assert digest.unread == ()
    assert "98-70" in digest.listed_text
    assert "98-08" not in digest.listed_text


def test_a_page_of_dispositions_alone_reads_though_its_caption_is_missing():
    """Rows of any kind make a digest: a title's page that never reads holds the whole code's
    snapshot incomplete."""
    wire = _title_98(formerly_codified(["Chapter 98-08"])).replace(b"CEMETERY BOARD", b"")
    digest = parse_digest(wire, "WAC")
    assert digest.caption is None
    assert digest.rows == () and digest.unread == ()
    assert digest.readable


@pytest.mark.parametrize(
    "end",
    [
        # Under no heading of the part: an article's heading is the current list's own.
        "<table><tr><td>Chapter 98-08</td></tr></table>",
        # In the list above the part.
        "<table><tr><td>Chapter 98-08</td></tr></table>" + formerly_codified([]),
        # Another title's, no chapter's number, a sentence, and one said beside other text.
        formerly_codified(["Chapter 99-08", "Chapter 33A", "Chapter 98-08 see 98-70"]),
        formerly_codified([]).replace("<td /><td />", "<td>Chapter 98-08</td><td>Rules</td>"),
        "",
    ],
)
def test_only_a_chapters_own_heading_in_that_part_says_so(end):
    assert parse_digest(_title_98(end), "WAC").formerly_codified == ()


def test_a_digest_with_no_such_part_is_listed_text_throughout():
    digest = parse_digest(ocr_wire("rcw_title_15_file"), "RCW")
    assert digest.formerly_codified == ()
    assert "15.140" in digest.listed_text


def test_the_title_digest_lists_the_chapters_its_listing_does():
    digest = parse_digest(ocr_wire("rcw_title_15_file"), "RCW")
    assert digest.cite == "15"
    assert digest.caption == "AGRICULTURE AND MARKETING"
    chapters = [r.cite for r in digest.current]
    assert len(chapters) == 49
    assert "15.14" in chapters and "15.140" in chapters
    assert digest.current[3].caption == (
        "Horticultural plants, Christmas trees, and facilities—Inspection and licensing."
    )
    listing = parse_listing(ocr_wire("rcw_title_15_listing"), ocr_url("rcw_title_15_listing"))
    assert chapters == [c for c, _ in title_contents(listing, "RCW", "15").chapters]


def _digest(rows: str, caption: str = "A CHAPTER") -> bytes:
    return (
        '<html><body><h3><!-- field: Citations -->Chapter  <a href="x">15.99</a> RCW'
        "<!-- field: --></h3><h3><!-- field: CaptionsTitles -->"
        f"{caption}<!-- field: --></h3><table>{rows}</table></body></html>"
    ).encode()


def test_whitespace_runs_become_one_space_and_entities_are_read():
    wire = _digest("<tr><td>15.99.010</td><td>  Fees &amp;\r\n   charges.  </td></tr>")
    expected = DigestRow(1, "15.99.010", "Fees & charges.", None)
    assert parse_digest(wire, "RCW").current == (expected,)


@pytest.mark.parametrize(
    ("caption", "retired"),
    [
        ("Repealed.", "repealed"),
        ("Expired.", "expired"),
        ("Decodified.", "decodified"),
        ("Recodified as RCW 15.100.010.", "recodified"),
        ("Repealed fees.", None),  # a caption that happens to start with the word
    ],
)
def test_a_listed_row_that_says_it_left_the_code_is_retired_not_current(caption, retired):
    wire = _digest(f"<tr><td>15.99.020</td><td>{caption}</td></tr>")
    [row] = parse_digest(wire, "RCW").rows
    assert row.retired == retired


def test_a_row_whose_cite_does_not_fit_is_counted_never_dropped_silently():
    wire = _digest(
        "<tr><td>15.99.010</td><td>Fine.</td></tr><tr><td>15.99.0x0</td><td>Odd.</td></tr>"
    )
    digest = parse_digest(wire, "RCW")
    assert [r.cite for r in digest.current] == ["15.99.010"]
    assert digest.unread == ("15.99.0x0 Odd.",)


#: Title 62A's Article 1 as served (2026-12-23, raw store): no chapter in its heading, a part's
#: name in a row of one cell, and the sections hyphenated.
_ARTICLE = (
    b'<html><body><h3 style="margin:0;"><!-- field: Citations -->Article 1<!-- field: --></h3>'
    b"<h3><!-- field: CaptionsTitles --><div>GENERAL PROVISIONS</div><!-- field: --></h3>"
    b'<h3>Sections</h3><table><tr><td colspan="3"><div>PART 1</div></td></tr>'
    b"<tr><td><a>HTML</a><a>PDF</a></td><td> <a>62A.1-101</a></td><td>Short titles.</td></tr>"
    b"<tr><td><a>HTML</a><a>PDF</a></td><td> <a>62A.1-102</a></td><td>Scope of Article.</td></tr>"
    b"</table></body></html>"
)


def test_the_uniform_commercial_codes_hyphenated_sections_are_read():
    """62A.1-101, not 62A.1.101 (#761): 656 sections were lost to the shape."""
    digest = parse_digest(_ARTICLE, "RCW")
    assert digest.caption == "GENERAL PROVISIONS"
    assert digest.headings == ("PART 1",)
    assert digest.current == (
        DigestRow(1, "62A.1-101", "Short titles.", None),
        DigestRow(2, "62A.1-102", "Scope of Article.", None),
    )
    assert digest.unread == ()
    assert digest.cite is None  # "Article 1" is all the page says


def test_a_hyphenated_section_of_another_chapter_does_not_fit():
    wire = _ARTICLE.replace(b"Article 1<", b"Chapter 62A.1 RCW<").replace(
        b"62A.1-102", b"62A.10-102"
    )
    digest = parse_digest(wire, "RCW")
    assert digest.cite == "62A.1"
    assert [r.cite for r in digest.current] == ["62A.1-101"]
    assert digest.unread == ("HTMLPDF 62A.10-102 Scope of Article.",)


def test_an_unread_row_after_the_current_list_is_counted_apart():
    """The WAC's dispositions are not current law: an odd cite there loses no section (#761)."""
    wire = ocr_wire("wac_chapter_314_55_file").replace(b"314-55-081", b"314-55-081-A")
    digest = parse_digest(wire, "WAC")
    assert len(digest.current) == 85
    assert digest.unread == ()
    [row] = digest.unread_after_list
    assert row.startswith("314-55-081-A Who can apply")
    assert len(digest.retired) == 7
    assert digest.retired[0].ordinal == 87  # the unread row keeps its place


def test_unread_rows_are_the_lists_own_when_no_row_fits():
    """A list lost whole is loud, whatever table it is in: nothing marks where it ended."""
    rows = "<tr><td>15.99:010</td><td>One.</td></tr></table><table>"
    digest = parse_digest(_digest(rows + "<tr><td>15.99:020</td><td>Two.</td></tr>"), "RCW")
    assert digest.unread == ("15.99:010 One.", "15.99:020 Two.")
    assert digest.unread_after_list == ()


def test_an_unread_table_before_the_list_is_loud():
    rows = "<tr><td>15.99:010</td><td>One.</td></tr></table><table>"
    digest = parse_digest(_digest(rows + "<tr><td>15.99.020</td><td>Two.</td></tr>"), "RCW")
    assert [r.cite for r in digest.current] == ["15.99.020"]
    assert digest.unread == ("15.99:010 One.",)


_APP = "http://app.leg.wa.gov/WAC/default.aspx?cite="


def _section(cite: str, caption: str, linked: str | None = None) -> str:
    """A chapter page's section row: its HTML and PDF links, its cite, its caption."""
    link = _APP + (cite if linked is None else linked)
    return (
        f'<tr><td><a href="{link}">HTML</a><a href="{link}&amp;pdf=true">PDF</a></td>'
        f"<td><!--nohref-->{cite}</td><td>{caption}</td></tr>"
    )


def _part(heading: str, *rows: tuple[str, str]) -> str:
    """A part's heading, and the table of notes it holds (296-24 WAC, 2026-12-26)."""
    cells = "".join(
        f"<tr><td><div>{lead}</div></td><td><div>{text}</div></td></tr>" for lead, text in rows
    )
    return f'<tr><td colspan="3"><div>{heading}</div><table>{cells}</table></td></tr>'


@pytest.mark.parametrize(
    ("lead", "text"),
    [
        ("Note:", "Safety procedures have been moved to chapter 15.98 RCW."),
        ("NOTE:", "RCW 15.99.170 through 15.99.180 have been repealed."),
        ("Reviser's caution", "The word is not the rule."),
        (" ", "Residential property renovation rules."),
    ],
)
def test_a_note_under_a_part_heading_is_counted_apart_and_kept(lead, text):
    """Editorial lines of nine WAC chapters (41 rows, 2026-12-26): no section's row stands in a
    table of its own inside a heading, and none leads with words."""
    rows = _section("15.99.010", "One.") + _part("PART B", (lead, text))
    digest = parse_digest(_digest(rows + _section("15.99.020", "Two.")), "RCW")
    assert digest.notes == (f"{lead} {text}".strip(),)
    assert digest.unread == digest.unread_after_list == ()
    # It keeps its place, as a row unread does.
    assert [(r.cite, r.ordinal) for r in digest.current] == [("15.99.010", 1), ("15.99.020", 3)]


def test_a_note_that_links_the_section_it_cites_is_still_a_note():
    text = f'Fees have been moved to RCW <a href="{_APP}15.98.010">15.98.010</a>.'
    rows = _part("PART B", ("Note:", text)) + _section("15.99.010", "One.")
    digest = parse_digest(_digest(rows), "RCW")
    assert digest.notes == ("Note: Fees have been moved to RCW 15.98.010.",)
    assert digest.unread == ()


def test_a_row_its_table_closes_is_not_lost():
    """HTML lets ``</table>`` close an open cell and row: neither goes uncounted (CR 57)."""
    rows = _part("PART B", ("15.99:010", "Fees.")).replace("</div></td></tr></table>", "</table>")
    digest = parse_digest(_digest(_section("15.99.020", "Two.") + rows), "RCW")
    assert digest.unread == ("15.99:010 Fees.",)
    assert digest.headings == ("PART B",)


@pytest.mark.parametrize(
    "row",
    [
        "<tr><td>HTML</td><td>15.99.010</td><td>One.</td>",  # the next row closes it
        "<tr><td>HTML</td><td>15.99.010</td><td>One.",
        "<tr><td>HTML</td><td>15.99.010</td><td>One.</tr>",
        "<tr><td>HTML<td>15.99.010<td>One.</td></tr>",
    ],
)
def test_a_section_whose_tags_are_left_open_is_not_lost(row):
    """HTML lets the next cell or row close the last one; none on file does (2026-12-26)."""
    digest = parse_digest(_digest(row + _section("15.99.020", "Two.")), "RCW")
    assert [(r.cite, r.caption) for r in digest.current] == [
        ("15.99.010", "One."),
        ("15.99.020", "Two."),
    ]
    assert digest.headings == digest.unread == ()


def test_a_heading_that_holds_a_table_is_still_a_heading():
    rows = _part("PART A", ("Note:", "Moved.")) + _section("15.99.010", "One.")
    assert parse_digest(_digest(rows), "RCW").headings == ("PART A",)


def test_a_section_whose_caption_holds_a_table_is_still_a_section():
    row = _section("15.99.010", "Fees.<table><tr><td>Note:</td><td>Moved.</td></tr></table>")
    digest = parse_digest(_digest(row), "RCW")
    assert [(r.cite, r.caption) for r in digest.current] == [("15.99.010", "Fees.")]
    assert digest.notes == ("Note: Moved.",)


@pytest.mark.parametrize(
    "row",
    [
        "<tr><td>Note:</td><td>Moved.</td></tr>",  # in the list itself, where sections stand
        _part("PART B", ("15.99:010", "Fees.")),  # what may be a cite
        _part("PART B", ("", "15.99:010 Fees.")),
        _part("PART B", ("", "§ 15.99:010 Fees.")),
        _part("PART B", ("", "(15.99:010) Fees.")),
        _part("PART B").replace("<table>", "<table>" + _section("Subject", "Fees.")),  # linked
        _part("PART B", (f'<a href="{_APP}15.99.010">HTML</a>', "Fees.")),  # its cite's cell lost
    ],
)
def test_a_row_that_may_be_a_lost_section_stays_loud(row):
    digest = parse_digest(_digest(_section("15.99.020", "Two.") + row), "RCW")
    assert len(digest.unread) == 1
    assert digest.notes == ()


def test_a_blank_row_whose_links_name_nothing_is_no_section():
    """230-10 WAC prints one: no cite, no caption, and links to ``cite=``."""
    rows = _section("", "") + _section("15.99.010", "One.")
    digest = parse_digest(_digest(rows), "RCW")
    assert digest.notes == ("HTMLPDF",)
    assert digest.unread == ()
    assert digest.current[0].ordinal == 2


@pytest.mark.parametrize(
    "row",
    [
        _section("", "", linked="15.99.010"),  # its link says which section it lost
        _section("", "Fees."),
        _section("", "").replace("cite=", "id="),  # a link of another kind
        _section("", "").replace("<a href", "<b title").replace("</a>", "</b>"),  # none
    ],
)
def test_a_row_with_no_cite_that_says_more_stays_loud(row):
    digest = parse_digest(_digest(row + _section("15.99.020", "Two.")), "RCW")
    assert len(digest.unread) == 1
    assert digest.notes == ()


def test_a_note_past_the_current_list_is_one_of_its_rows():
    rows = _section("15.99.010", "One.") + "</table><table>" + _part("B", ("Note:", "Moved."))
    digest = parse_digest(_digest(rows), "RCW")
    assert digest.unread_after_list == ("Note: Moved.",)
    assert digest.notes == ()


def test_a_page_of_notes_alone_is_readable():
    wire = _digest(_part("PART A", ("Note:", "Moved.")), caption="")
    assert parse_digest(wire, "RCW").readable


def test_a_wac_cite_is_not_read_under_the_rcw():
    wire = _digest("<tr><td>314-55-005</td><td>Purpose.</td></tr>")
    digest = parse_digest(wire, "RCW")
    assert digest.current == ()
    assert digest.unread == ("314-55-005 Purpose.",)


def test_a_chapter_with_no_current_sections_is_still_readable():
    wire = _digest("<tr><td>15.99.010</td><td>Repealed.</td></tr>")
    digest = parse_digest(wire, "RCW")
    assert digest.current == ()
    assert digest.readable


@pytest.mark.parametrize(
    "wire",
    [b"", b"<html><body>Service Unavailable</body></html>", b"<html><table></table></html>"],
)
def test_a_page_with_no_caption_and_no_rows_is_unreadable(wire):
    assert not parse_digest(wire, "RCW").readable


def test_links_are_never_followed_only_their_text_is_read():
    """Every link in a digest points to app.leg.wa.gov (robots: Disallow /)."""
    digest = parse_digest(ocr_wire("rcw_chapter_15_140_file"), "RCW")
    assert all("app.leg.wa.gov" not in r.caption for r in digest.rows)
