"""A telephone directory edition's committee lists (#678): read by shape, from extracted lines.

The parser cases read small extracted-text fixtures (``tests/fixtures/directory/``): the word
lines pdfplumber gives for an edition's list pages, cut to what each case needs. No test reads
a whole edition, and none reaches the network.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from usa_wa_adapter_legislature.committee_actions.officers import classify_position
from usa_wa_adapter_legislature.leg_documents.directory_officers import (
    LEGEND_NOTE,
    LEGENDS,
    OCR_STARS,
    PROBLEM_ENTRY_UNREADABLE,
    PROBLEM_READING_AMBIGUOUS,
    PROBLEM_SIZE_MISMATCH,
    DirectoryEdition,
    ListedCommittee,
    ListedEntry,
    page_columns,
    read_directory,
    read_directory_columns,
)
from usa_wa_adapter_legislature.roster_pdf.normalize import PageWords, Word

pytestmark = pytest.mark.usefixtures("no_network")

_FIXTURES = Path(__file__).parent / "fixtures" / "directory"
_E1992 = LEGENDS["1992-telephone-directory"]
_E2005 = LEGENDS["2005-telephone-directory-rev"]
_E2019 = LEGENDS["2019-telephone-directory"]


def _columns(name: str) -> list[list[str]]:
    """A fixture's columns: its ``===== COLUMN`` sections, each a list of printed lines. The
    first line is the fixture's own provenance note."""
    columns: list[list[str]] = []
    for line in (_FIXTURES / name).read_text().splitlines()[1:]:
        if line.startswith("===== COLUMN"):
            columns.append([])
        else:
            columns[-1].append(line)
    return columns


def _committee(edition: DirectoryEdition, chamber: str, name: str) -> ListedCommittee:
    (found,) = [
        c
        for listed in edition.lists
        if listed.chamber == chamber
        for c in listed.committees
        if c.name == name
    ]
    return found


def _officers(committee: ListedCommittee) -> list[tuple[str, str | None, str | None]]:
    return [(e.surname, e.initials, e.position) for e in committee.entries if e.position]


# --- the 1992 Senate: commas between members, initials before the surname ---------------


@pytest.fixture(scope="module")
def senate_1992() -> DirectoryEdition:
    return read_directory_columns(_columns("1992_senate.txt"), legends=_E1992)


def test_a_list_is_read_with_its_chamber_and_printed_year(senate_1992):
    (listed,) = senate_1992.lists
    assert (listed.chamber, listed.year) == ("Senate", 1992)
    assert len(listed.committees) == 14
    assert all(c.problem is None for c in listed.committees)


def test_commas_separate_plain_members_and_each_block_reads_to_its_printed_size(senate_1992):
    agriculture = _committee(senate_1992, "Senate", "Agriculture and Water Resources")
    assert agriculture.size == 7 == len(agriculture.entries)
    assert _officers(agriculture) == [
        ("Barr", None, "Chair"),
        ("Anderson", None, "Vice Chair"),
        ("Hansen", None, "Ranking Minority Member"),
    ]


def test_an_initial_printed_before_the_surname_is_read(senate_1992):
    children = _committee(senate_1992, "Senate", "Children and Family Services")
    assert _officers(children)[1] == ("Smith", "L", "Vice Chair")
    assert children.entries[1].printed == "L. Smith"


def test_a_title_wrapped_onto_the_next_line_still_belongs_to_its_name(senate_1992):
    commerce = _committee(senate_1992, "Senate", "Commerce and Labor")
    assert _officers(commerce)[:2] == [("Matson", None, "Chair"), ("Anderson", None, "Vice Chair")]


def test_a_legend_note_is_no_title_so_the_inline_one_stands(senate_1992):
    """``•••Pritchard, Chair``: the legend's three stars say the Lt. Governor votes; the
    title is the one printed inline."""
    rules = _committee(senate_1992, "Senate", "Rules")
    assert _officers(rules)[0] == ("Pritchard", None, "Chair")


def test_two_vice_chairs_and_an_assistant_ranking_member(senate_1992):
    transportation = _committee(senate_1992, "Senate", "Transportation")
    assert _officers(transportation) == [
        ("Patterson", None, "Chair"),
        ("Nelson", None, "Vice Chair"),
        ("von Reichbauer", None, "Vice Chair"),
        ("Madsen", None, "Assistant Ranking Minority Member"),
        ("Vognild", None, "Ranking Minority Member"),
    ]


def test_a_parenthesised_qualifier_qualifies_the_starred_title(senate_1992):
    """``*Niemi (Appropriations)``, ``*Rinehart`` / ``(Capital)`` across a line wrap."""
    ways = _committee(senate_1992, "Senate", "Ways and Means")
    assert ways.size == 23 == len(ways.entries)
    assert _officers(ways)[2:] == [
        ("Niemi", None, "Ranking Minority Member, Appropriations"),
        ("Rinehart", None, "Ranking Minority Member, Capital"),
    ]


def test_a_line_in_no_block_inside_the_list_is_kept_unplaced(senate_1992):
    """A subcommittee prints no size; it is no block, and is named rather than dropped."""
    (listed,) = senate_1992.lists
    assert listed.unplaced == ("Subcommittee on Corrections - Thorsness, Chair.",)


# --- the 1992 House: OCR noise ---------------------------------------------------------


@pytest.fixture(scope="module")
def house_1992() -> DirectoryEdition:
    return read_directory_columns(_columns("1992_house.txt"), legends=_E1992)


def test_a_misread_brace_still_opens_a_block(house_1992):
    environmental = _committee(house_1992, "House", "Environmental Affairs")
    assert environmental.size == 13 == len(environmental.entries)


def test_a_suffix_belongs_to_the_name_before_it(house_1992):
    financial = _committee(house_1992, "House", "Financial Institutions and Insurance")
    assert financial.problem is None
    assert _officers(financial)[1] == ("Zellinsky", None, "Vice Chair")
    assert financial.entries[1].printed == "Zellinsky, Sr."


def test_a_size_that_counts_a_suffix_as_a_name_still_checks(house_1992):
    """The 1992 House prints each block holding a ``Sr.`` one over its names: Health Care
    (12) lists eleven members, ``Paris, Sr.`` among them."""
    health = _committee(house_1992, "House", "Health Care")
    assert (health.size, len(health.entries), health.problem) == (12, 11, None)


def test_a_size_that_leaves_out_the_member_a_legend_note_marks_still_checks(senate_1992):
    """The 1992 Senate's Rules (18) prints the Lt. Governor, starred as a voting member, and
    eighteen senators."""
    rules = _committee(senate_1992, "Senate", "Rules")
    assert (rules.size, len(rules.entries), rules.problem) == (18, 19, None)


def test_a_block_whose_names_miss_its_size_otherwise_is_refused(house_1992, senate_2019):
    """``FraSl'r, Heavey. Jacobsen``: a period read for a comma joins two names; and the 2019
    Senate's Transportation (14) prints fifteen names."""
    assert _committee(house_1992, "House", "Capital Facilities & Financing").problem == (
        PROBLEM_SIZE_MISMATCH
    )
    assert _committee(senate_2019, "Senate", "Transportation").problem == PROBLEM_SIZE_MISMATCH


def test_a_head_whose_size_is_misread_is_no_block_and_its_lines_are_named(house_1992):
    """``Housing (B)``: the 8 is read as a B. Its lines sit between two blocks."""
    (listed,) = house_1992.lists
    assert not [c for c in listed.committees if c.name.startswith("Housing")]
    assert listed.unplaced[0].startswith("Housing (B)-Nelson, Chair;")
    assert _committee(house_1992, "House", "Human Services").size == 11


def test_the_legend_at_a_page_foot_and_the_page_break_split_no_block(house_1992):
    higher = _committee(house_1992, "House", "Higher Education")
    assert higher.problem is None and len(higher.entries) == 13


# --- the 2019 Senate: semicolons, wrapped heads, six stars ------------------------------


@pytest.fixture(scope="module")
def senate_2019() -> DirectoryEdition:
    return read_directory_columns(_columns("2019_senate.txt"), legends=_E2019)


def test_a_head_wrapped_before_its_size_keeps_its_whole_name(senate_2019):
    names = [c.name for listed in senate_2019.lists for c in listed.committees]
    assert "Financial Institutions, Economic Development & Trade" in names
    assert "Behavioral Health Subcommittee to Health & Long Term Care" in names


def test_a_surname_wrapped_across_lines_is_one_name(senate_2019):
    agriculture = _committee(senate_2019, "Senate", "Agriculture, Water, Natural Resources & Parks")
    assert _officers(agriculture)[0] == ("Van De Wege", None, "Chair")


def test_a_spaced_initial_is_still_an_initial(senate_2019):
    financial = _committee(
        senate_2019, "Senate", "Financial Institutions, Economic Development & Trade"
    )
    assert _officers(financial)[2] == ("Wilson", "L", "Ranking Member")


def test_every_star_count_reads_its_curated_title(senate_2019):
    environment = _committee(senate_2019, "Senate", "Environment, Energy & Technology")
    assert _officers(environment)[2:] == [
        ("Ericksen", None, "Ranking Member"),
        ("Fortunato", None, "Asst. Ranking Member, Environment"),
        ("Sheldon", None, "Asst. Ranking Member, Energy & Technology"),
    ]


def test_a_qualified_title_keeps_its_whole_qualifier(senate_2019):
    ways = _committee(senate_2019, "Senate", "Ways & Means")
    assert _officers(ways)[:3] == [
        ("Rolfes", None, "Chair"),
        ("Frockt", None, "Vice Chair, Operating, Capital Lead"),
        ("Mullet", None, "Capital Budget Cabinet"),
    ]


def test_the_lt_governor_is_read_as_printed_for_the_caller_to_refuse(senate_2019):
    rules = _committee(senate_2019, "Senate", "Rules")
    assert _officers(rules)[0] == ("Habib", None, "Chair")


def test_a_running_head_is_no_chamber_change_and_no_block_text(senate_2019):
    (listed,) = senate_2019.lists
    assert listed.chamber == "Senate" and len(listed.committees) == 16
    assert listed.unplaced == ()


# --- the 2005 spread: fused titles, party tags ------------------------------------------


def test_a_title_fused_to_its_qualifier_is_split_at_the_title():
    edition = read_directory_columns(_columns("2005_senate.txt"), legends=_E2005)
    early = _committee(edition, "Senate", "Early Learning, K-12 & Higher Education")
    assert _officers(early)[:3] == [
        ("McAuliffe", None, "Chair"),
        ("Pridemore", None, "Vice Chair, Higher Education"),
        ("Weinstein", None, "Vice Chair, Early Learning and K-12"),
    ]
    ways = _committee(edition, "Senate", "Ways & Means")
    assert _officers(ways)[1:3] == [
        ("Fraser", None, "Vice Chair, Capital Budget"),
        ("Doumit", None, "Vice Chair, Operating Budget"),
    ]


def test_a_spread_column_reads_its_year_from_the_list_heading_not_the_slug_line():
    edition = read_directory_columns(_columns("2005_senate.txt"), legends=_E2005)
    (listed,) = edition.lists
    assert (listed.chamber, listed.year, len(listed.committees)) == ("Senate", 2005, 14)


def test_a_party_tag_after_a_title_is_dropped():
    edition = read_directory_columns(_columns("2005_house.txt"), legends=_E2005)
    judiciary = _committee(edition, "House", "Judiciary")
    assert _officers(judiciary) == [
        ("Lantz", None, "Chair"),
        ("Flannigan", None, "Vice Chair"),
        ("Williams", None, "Vice Chair"),
        ("Priest", None, "Ranking Minority Member"),
        ("Rodne", None, "Asst. Ranking Minority Member"),
    ]
    local = _committee(edition, "House", "Local Government")
    assert ("Sullivan", "B", None) in [(e.surname, e.initials, e.position) for e in local.entries]


# --- refusals ---------------------------------------------------------------------------


def _list(*lines: str, year: str = "2003", chamber: str = "Senate") -> DirectoryEdition:
    return read_directory_columns(
        [[f"{year} Membership of", f"{chamber} Standing Committees", *lines]],
        legends={chamber: {1: "Ranking Minority Member"}},
    )


def test_a_block_that_misses_its_printed_size_is_refused_whole():
    """``Snyder *Stevens``: a lost comma makes two names one."""
    edition = _list("Education (4) - Brown, Chair; Snyder *Stevens, Swecker.")
    (committee,) = edition.lists[0].committees
    assert (committee.problem, committee.entries) == (PROBLEM_SIZE_MISMATCH, ())


def test_an_unreadable_officer_is_refused_alone_while_its_block_holds_its_size():
    edition = _list("Education (3) - Brown, Chair; *R~Silll!SS('n, Swecker.")
    (committee,) = edition.lists[0].committees
    assert committee.problem is None
    assert committee.entries[1] == ListedEntry(
        printed="R~Silll!SS('n",
        surname=None,
        initials=None,
        position="Ranking Minority Member",
        problem=PROBLEM_ENTRY_UNREADABLE,
    )


def test_stars_no_legend_explains_keep_their_stars_as_the_title():
    edition = _list("Education (2) - Brown, Chair; **Swecker.")
    assert edition.lists[0].committees[0].entries[1].position == "**"


def test_a_starred_entry_with_its_own_title_is_unreadable_unless_the_stars_are_a_note():
    edition = _list("Education (2) - *Brown, Chair; Swecker.")
    assert edition.lists[0].committees[0].entries[0].problem == PROBLEM_ENTRY_UNREADABLE


def test_a_list_with_no_heading_reads_no_chamber_and_no_year():
    edition = read_directory_columns([["Education (2) - Brown, Chair; Swecker."]])
    (listed,) = edition.lists
    assert (listed.chamber, listed.year) == (None, None)
    assert _officers(listed.committees[0]) == [("Brown", None, "Chair")]


def test_lines_after_the_last_block_are_outside_the_list():
    edition = _list(
        "Education (2) - Brown, Chair; Swecker.",
        "2003 Member Assignments to",
        "Brown, Jane—Education, Chair",
    )
    assert edition.lists[0].unplaced == ()


def test_each_chamber_heading_opens_its_own_list():
    edition = read_directory_columns(
        [
            ["2003 Membership of", "Senate Standing Committees", "Rules (2) - Owen, Chair; Eide."],
            ["2003 Membership of", "House Standing Committees", "Rules (2) - Chopp, Chair; Ahern."],
        ]
    )
    assert [(listed.chamber, listed.year) for listed in edition.lists] == [
        ("Senate", 2003),
        ("House", 2003),
    ]


# --- the curated legends ----------------------------------------------------------------


def test_every_curated_legend_names_titles_or_a_note():
    for chambers in LEGENDS.values():
        for chamber, legend in chambers.items():
            assert chamber in ("House", "Senate")
            assert legend and all(stars >= 1 for stars in legend)
            for title in legend.values():
                read = None if title == LEGEND_NOTE else classify_position(title)
                assert read is None or read.kind is not None or read.excluded


# --- page geometry and the PDF ----------------------------------------------------------


def _page(width: float, height: float, *lines: tuple[str, float, float]) -> PageWords:
    words = [Word(text=t, x0=x, x1=x + 4 * len(t), top=top) for t, x, top in lines]
    return PageWords(page_number=1, width=width, height=height, words=words)


def test_a_page_wider_than_tall_is_a_spread_read_left_then_right():
    page = _page(468, 432, ("Right", 300, 10), ("Left", 20, 10), ("Lower", 20, 30))
    assert page_columns(page) == [["Left", "Lower"], ["Right"]]


def test_a_portrait_page_is_one_column():
    page = _page(234, 432, ("Second", 20, 30), ("First", 20, 10))
    assert page_columns(page) == [["First", "Second"]]


def test_bytes_that_are_no_pdf_read_as_none():
    assert read_directory(b"not a pdf") is None


def _text_pdf(*pages: tuple[str, ...], twice: bool = False) -> bytes:
    """A portrait PDF, one page per tuple of printed lines (Helvetica, 10 pt, 14 pt apart);
    ``twice`` draws every line twice in one place, as a fake bold does."""
    count = len(pages)
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids ["
        + " ".join(f"{4 + 2 * i} 0 R" for i in range(count))
        + f"] /Count {count} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, lines in enumerate(pages):
        ops = ["BT", "/F1 10 Tf", "20 700 Td"]
        for line in lines:
            ops += [f"({line}) Tj", "0 0 Td", f"({line}) Tj"] if twice else [f"({line}) Tj"]
            ops.append("0 -14 Td")
        stream = "\n".join([*ops, "ET"])
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 800] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>"
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    body, offsets = "%PDF-1.4\n", []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n{obj}\nendobj\n"
    xref = len(body)
    body += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    body += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    body += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    return body.encode("latin-1")


def test_an_edition_is_read_from_its_list_pages_and_the_page_after_each():
    """Page 1 is front matter; page 2 holds the list's head and page 3 its last line; page 4
    is the next section, not read. A block on page 5 is none of the list: an unread page
    breaks it, so the block opens a list of its own, with no heading, for the caller to
    refuse."""
    wire = _text_pdf(
        ("2003 Regular Session", "Legislative Hotline"),
        ("2003 Membership of", "Senate Standing Committees", "Rules (3) - Owen, Chair;"),
        ("Eide, Vice Chair; *Franklin.",),
        ("2003 Member Assignments to", "Brown, Lisa - Education, Chair"),
        ("Joint Committee (2) - Brown, Chair; Eide.",),
    )
    edition = read_directory(wire, legends={"Senate": {1: "Ranking Minority Member"}})
    assert edition is not None
    listed, joint = edition.lists
    assert (listed.chamber, listed.year) == ("Senate", 2003)
    assert (joint.chamber, joint.year, joint.committees[0].name) == (None, None, "Joint Committee")
    (rules,) = listed.committees
    assert _officers(rules) == [
        ("Owen", None, "Chair"),
        ("Eide", None, "Vice Chair"),
        ("Franklin", None, "Ranking Minority Member"),
    ]


def test_a_head_with_no_dash_still_opens_its_block():
    """The 2018 House prints its names straight after the size."""
    edition = _list(
        "Agriculture & Natural Resources (15) Blake, Chair (D);",
        "Chapman, Vice Chair (D); *Buys; **Dent; Chandler;",
        "Fitzgibbon; Kretz; Lytton; Orcutt; Pettigrew; Robinson;",
        "Schmick; Springer; Stanford; Walsh",
        year="2018",
        chamber="House",
    )
    (committee,) = edition.lists[0].committees
    assert committee.name == "Agriculture & Natural Resources" and committee.problem is None
    assert _officers(committee)[:2] == [("Blake", None, "Chair"), ("Chapman", None, "Vice Chair")]


def test_the_tied_houses_co_chairs_are_read_inline_beside_a_garbled_plain_member():
    """1999: the House tied 49-49 and each committee had a co-chair from each caucus."""
    edition = _list(
        "Agriculture & Ecology (14)-Chandler, G., Co-Chair (R);",
        "Linville, Co-Chair (D); Cooper, Vice Chair (D); Koster,",
        "Vice Chair (R); Anderson; Chandler, B; Dt>lvin;",
        "Fortunato; Grant; Reardon; Schoesler; Stensen; Sump;",
        "Wood",
        year="1999",
        chamber="House",
    )
    (committee,) = edition.lists[0].committees
    assert committee.problem is None
    assert _officers(committee) == [
        ("Chandler", "G", "Co-Chair"),
        ("Linville", None, "Co-Chair"),
        ("Cooper", None, "Vice Chair"),
        ("Koster", None, "Vice Chair"),
    ]
    assert committee.entries[6].problem == PROBLEM_ENTRY_UNREADABLE


# --- the comma grammar's slips, measured on the editions ---------------------------------


def test_a_comma_where_a_semicolon_belongs_is_read_the_way_the_size_fits():
    """1993 Senate: ``Vognild, Chair, Loveland, Vice Chair (Eastern Washington);``. Read with
    a qualifier after every title, the block numbers 14; with names after a title, its
    printed 15. A parenthesised qualifier qualifies an inline title too."""
    edition = _list(
        "Transportation (15) - Vognild, Chair, Loveland, Vice Chair",
        "(Eastern Washington); Skratek, Vice Chair (Western",
        "Washington); Barr, Drew, Haugen, *Nelson, Oke, Prentice,",
        "Prince, M. Rasmussen, Sellar, Sheldon, von Reichbauer,",
        "Winsley.",
        year="1993",
    )
    (committee,) = edition.lists[0].committees
    assert committee.problem is None
    assert _officers(committee) == [
        ("Vognild", None, "Chair"),
        ("Loveland", None, "Vice Chair, Eastern Washington"),
        ("Skratek", None, "Vice Chair, Western Washington"),
        ("Nelson", None, "Ranking Minority Member"),
    ]


def test_a_block_whose_size_fits_both_readings_is_refused():
    """``Brown, Sr., Chair, Smith; Jones.`` (3): a chair qualified ``Smith`` beside one name,
    the suffix counted as a name; or a chair and two names. Which, is never guessed."""
    edition = _list("Education (3) - Brown, Sr., Chair, Smith; Jones.")
    assert edition.lists[0].committees[0].problem == PROBLEM_READING_AMBIGUOUS


def test_an_empty_name_between_two_separators_is_no_name():
    """1996 House: ``Lambert, Vice Chairman;, *Tokuda``."""
    edition = _list("Children & Family Services (3) - Cooke, Chairman;, *Tokuda, Boldt.")
    (committee,) = edition.lists[0].committees
    assert committee.problem is None
    assert _officers(committee) == [
        ("Cooke", None, "Chairman"),
        ("Tokuda", None, "Ranking Minority Member"),
    ]


def test_an_ocr_reading_of_a_title_word_is_read_through_a_curated_map():
    """1995 House ``Chainnan``, 1997 House ``Chait``: each read as printed would be a name,
    and the block one over its size."""
    edition = _list(
        "Finance (3) - B. Thomas, Chairman; Carrell, Vice Chainnan; Crouse, Chait.", year="1995"
    )
    assert _officers(edition.lists[0].committees[0]) == [
        ("Thomas", "B", "Chairman"),
        ("Carrell", None, "Vice Chairman"),
        ("Crouse", None, "Chair"),
    ]


def test_a_printed_page_number_is_never_the_start_of_a_committees_name():
    edition = _list(
        "Education (2) - Brown, Chair; Smith.", "Page ·19", "Finance (2) - Jones, Chair; Lee."
    )
    assert [c.name for c in edition.lists[0].committees] == ["Education", "Finance"]
    assert edition.lists[0].unplaced == ()


def test_a_ranking_title_fused_to_its_qualifier_is_split_at_the_title():
    """2012 Senate Ways & Means: ``Parlette, Ranking Minority Member Capital (R)``."""
    edition = _list(
        "Ways & Means (3) -- Murray, Chair (D); Kilmer, Vice Chair, Capital Budget (D);",
        "Parlette, Ranking Minority Member Capital (R)",
        year="2012",
    )
    assert _officers(edition.lists[0].committees[0]) == [
        ("Murray", None, "Chair"),
        ("Kilmer", None, "Vice Chair, Capital Budget"),
        ("Parlette", None, "Ranking Minority Member, Capital"),
    ]


def test_glyphs_printed_twice_for_bold_are_read_once():
    """The 2009 edition draws each heading glyph twice (``JJuuddiicciiaarryy``)."""
    lines = (
        "2009 Membership of",
        "Senate Standing Committees",
        "Judiciary (2) - Kline, Chair;",
        "Tom",
    )
    edition = read_directory(_text_pdf(lines, twice=True))
    assert edition is not None
    assert [c.name for c in edition.lists[0].committees] == ["Judiciary"]


def test_a_title_after_a_title_qualifies_it_however_the_commas_are_read():
    """2016 Senate Ways & Means: ``Honeyford, Vice Chair, Capital Budget Chair (R)``."""
    edition = _list(
        "Ways & Means (3) - Hill, Chair (R); Honeyford, Vice Chair, Capital Budget",
        "Chair (R); *Hargrove",
        year="2016",
    )
    (committee,) = edition.lists[0].committees
    assert committee.problem is None
    assert _officers(committee)[1] == ("Honeyford", None, "Vice Chair, Capital Budget Chair")


def _stars_list(*lines: str, ocr_stars=None) -> DirectoryEdition:
    return read_directory_columns(
        [["1993 Membership of", "House Standing Committees", *lines]],
        legends={"House": {1: "Ranking Minority Member", 2: "Assistant Ranking Minority Member"}},
        ocr_stars=ocr_stars,
    )


_1993_HOUSE = {"'": 1, '"': 1, '""': 2, "..": 2, "...": 2}


def test_a_curated_ocr_reading_of_stars_is_read_as_the_stars():
    """1993 House prints its stars as ``•`` and ``**``; the OCR reads them ``'`` ``"`` and
    ``""`` ``..``, a name that reads as no name, its officer lost without the curated map."""
    edition = _stars_list(
        'Commerce (4) -Heavey, Chair; "Lisk, ""Chandler, Conway.',
        ocr_stars={"House": _1993_HOUSE},
    )
    assert _officers(edition.lists[0].committees[0]) == [
        ("Heavey", None, "Chair"),
        ("Lisk", None, "Ranking Minority Member"),
        ("Chandler", None, "Assistant Ranking Minority Member"),
    ]


def test_a_capital_the_ocr_split_off_after_curated_stars_is_rejoined():
    """``..B allasiotes``, ``...M orton`` (1993 House)."""
    edition = _stars_list(
        "Judiciary (3) -Appelwick, Chair; •Padden, ..B allasiotes.",
        "Capital Budget (2) -Wang, Chair; ...M orton.",
        ocr_stars={"House": _1993_HOUSE},
    )
    judiciary, capital = edition.lists[0].committees
    assert _officers(judiciary)[-1] == ("Ballasiotes", None, "Assistant Ranking Minority Member")
    assert _officers(capital)[-1] == ("Morton", None, "Assistant Ranking Minority Member")


def test_a_glyph_no_curated_map_names_is_never_read_as_stars():
    """1998 House ``Delvin,"Koster``: a stray mark on a plain member, its block's ranking
    members already starred. Uncurated, the name is unreadable and says so."""
    edition = _stars_list('Agriculture (2) -Chandler, Chair; "Koster.')
    entry = edition.lists[0].committees[0].entries[1]
    assert (entry.position, entry.problem) == (None, PROBLEM_ENTRY_UNREADABLE)


def test_a_curated_glyph_is_read_only_at_the_start_of_a_name():
    edition = _stars_list("Education (2) -O'Brien, Chair; Dorn.", ocr_stars={"House": _1993_HOUSE})
    assert _officers(edition.lists[0].committees[0]) == [("O'Brien", None, "Chair")]


def test_every_curated_ocr_star_reading_is_punctuation_for_an_edition_with_a_legend():
    for edition, chambers in OCR_STARS.items():
        for chamber, glyphs in chambers.items():
            assert chamber in LEGENDS[edition]
            for glyph, stars in glyphs.items():
                assert glyph and not any(c.isalnum() for c in glyph) and stars >= 1
                assert stars in LEGENDS[edition][chamber]


def test_an_en_dash_in_a_surname_is_a_hyphen():
    """2009, 2010 Senate ``Kohl–Welles``."""
    edition = _list("Health (2) - Kohl–Welles, Chair; Keiser.")
    assert _officers(edition.lists[0].committees[0]) == [("Kohl-Welles", None, "Chair")]


def test_a_lists_first_head_wrapped_before_its_size_keeps_its_name():
    """2017 Senate: ``Agriculture, Water, Trade & Economic Development`` / ``(11) — …``,
    the list's first block."""
    edition = _list(
        "Agriculture, Water, Trade & Economic Development",
        "(2) — Warnick, Chair; Hawkins.",
    )
    assert edition.lists[0].committees[0].name == (
        "Agriculture, Water, Trade & Economic Development"
    )


def test_an_unfinished_block_leaves_the_next_heads_wrapped_name_to_it():
    """2007 House: Appropriations Subcommittee on Education prints 19 and lists 18; its
    reading on never takes the next head's first line, ``Appropriations Subcommittee on
    General Government``, that joining completes nothing."""
    edition = _list(
        "Education (4) — Haigh, Chair; Quall; Wallace",
        "Appropriations Subcommittee on General Government",
        "& Audit Review (2) — Linville, Chair; Ericks.",
    )
    education, audit = edition.lists[0].committees
    assert education.problem == PROBLEM_SIZE_MISMATCH
    assert audit.name == "Appropriations Subcommittee on General Government & Audit Review"
    assert audit.problem is None


def test_a_surname_wrapped_onto_the_line_before_a_head_still_completes_its_block():
    edition = _list(
        "Agriculture (3) — Sullivan, Chair; Blake; Van",
        "De Wege",
        "Transportation (2) — Clibborn, Chair; Flannigan.",
    )
    agriculture, transportation = edition.lists[0].committees
    assert agriculture.entries[-1].surname == "Van De Wege"
    assert transportation.name == "Transportation"


def test_a_subcommittee_line_is_no_heads_name_and_is_named_unplaced():
    """2009 Senate: ``Subcommittee on International Relations – Shin, Chair`` between two
    blocks."""
    edition = _list(
        "Trade (3) — Kastama, Chair; Shin, Vice Chair; Kilmer",
        "Subcommittee on International Relations – Shin, Chair",
        "Environment (2) – Pridemore, Chair; Rockefeller",
    )
    listed = edition.lists[0]
    assert [c.name for c in listed.committees] == ["Trade", "Environment"]
    assert listed.unplaced == ("Subcommittee on International Relations – Shin, Chair",)


@pytest.mark.parametrize("footer", ["P11gc 18", "Pngc '19", "2222"])
def test_a_page_footer_is_no_heads_name(footer):
    """1997 ``P11gc 18``, ``Pngc '19`` (``Page 18``); 2021, 2023, 2025 House ``2222``."""
    edition = _list("Trade (1) — Kastama, Chair.", footer, "Finance (1) — Frockt, Chair.")
    assert [c.name for c in edition.lists[0].committees] == ["Trade", "Finance"]


def test_a_line_with_no_letter_is_furniture_never_an_unplaced_line():
    edition = _list("Trade (1) — Kastama, Chair.", "2222", "Finance (1) — Frockt, Chair.")
    assert edition.lists[0].unplaced == ()


@pytest.mark.parametrize(
    ("printed", "surname", "initials"),
    [
        ("R Fisher", "Fisher", "R"),  # 1993 House: the initial's period lost
        ("Sheldon T.", "Sheldon", "T"),  # 2001 Senate: the initial after, no comma
        ("Zellinsky Sr.", "Zellinsky", None),  # 1997 House: the suffix, no comma
    ],
)
def test_an_initial_or_suffix_printed_without_its_comma_is_still_read(printed, surname, initials):
    edition = _list(f"Education (2) - {printed}, Chair; Swecker.")
    entry = edition.lists[0].committees[0].entries[0]
    assert (entry.printed, entry.surname, entry.initials) == (printed, surname, initials)


@pytest.mark.parametrize("suffix", ["II", "JR", "Jr."])
def test_a_suffix_after_a_comma_is_never_read_as_initials(suffix):
    """``II`` and ``JR`` are one or two capitals, as ``J.R.`` is: a suffix is read first."""
    edition = _list(f"Education (2) - Smith, {suffix}, Chair; Swecker.")
    entry = edition.lists[0].committees[0].entries[0]
    assert (entry.surname, entry.initials, entry.position) == ("Smith", None, "Chair")
