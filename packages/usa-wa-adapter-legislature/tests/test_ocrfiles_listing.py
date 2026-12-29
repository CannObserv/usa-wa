"""The IIS directory-listing parser (#761): numbers, never the spacing (audit findings 2, 3, 11)."""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import pytest
from ocrfiles_fakes import ocr_header, ocr_url, ocr_wire

from usa_wa_adapter_legislature.ocrfiles.listing import (
    DirName,
    ListingEntry,
    UnreadableListing,
    chapter_contents,
    digest_url,
    listed_at,
    parse_listing,
    read_dir_name,
    root_titles,
    title_contents,
)

ROOT = "https://lawfilesext.leg.wa.gov/Law/RCW/"


def _entries(name: str) -> list[ListingEntry]:
    return parse_listing(ocr_wire(name), ocr_url(name))


def test_every_entry_of_the_rcw_root_has_its_date_and_an_absolute_https_href():
    entries = _entries("rcw_root_listing")
    assert len(entries) == 102  # 101 titles + Images/
    first = entries[0]
    assert first == ListingEntry(
        name="Images",
        href="https://lawfilesext.leg.wa.gov/Law/RCW/Images/",
        modified="2026-12-14T12:41",
        size=None,
        is_dir=True,
    )
    assert entries[1].modified == "2026-10-22T06:22"  # " 6:22 AM": padded, read as a number


def test_the_parent_link_is_not_an_entry():
    assert all("[To Parent" not in e.name for e in _entries("rcw_root_listing"))


def test_files_carry_their_size():
    entries = _entries("rcw_chapter_69_50_listing")
    digest = next(e for e in entries if e.name.endswith("CHAPTER.htm"))
    assert digest.size == 102478
    assert digest.is_dir is False
    assert digest.modified == "2026-10-22T06:27"
    pm = next(e for e in entries if e.name.endswith(".372.htm"))
    assert pm.modified == "2024-07-12T15:18"  # 3:18 PM


@pytest.mark.parametrize(
    ("name", "read"),
    [
        ("RCW  15  TITLE", DirName("RCW", "TITLE", "15")),
        ("RCW   9A TITLE", DirName("RCW", "TITLE", "9A")),  # the padding's last column
        ("RCW  28A TITLE", DirName("RCW", "TITLE", "28A")),
        ("RCW  15   TITLE", DirName("RCW", "TITLE", "15")),  # the title-digest directory
        ("RCW  15 . 04  CHAPTER", DirName("RCW", "CHAPTER", "15.04")),
        ("RCW  15 .140  CHAPTER", DirName("RCW", "CHAPTER", "15.140")),
        ("RCW  43 . 20A CHAPTER", DirName("RCW", "CHAPTER", "43.20A")),
        ("WAC 314  TITLE", DirName("WAC", "TITLE", "314")),
        ("WAC 314 - 55  CHAPTER", DirName("WAC", "CHAPTER", "314-55")),
        ("RCW 15 TITLE", DirName("RCW", "TITLE", "15")),  # any spacing at all
        ("Images", None),
        ("RCW  15 . 04  CHAPTER.htm", None),
        ("RCW  15 . 04  TITLE", None),  # a chapter's number where a title's belongs
        ("WAC 314 . 55  CHAPTER", None),  # an RCW separator under the WAC
        ("RCW  15  SECTION", None),
    ],
)
def test_read_dir_name(name, read):
    assert read_dir_name(name) == read


def test_the_root_lists_101_titles_and_drops_images():
    titles = root_titles(_entries("rcw_root_listing"), "RCW")
    assert len(titles) == 101
    numbers = [t for t, _ in titles]
    assert "9A" in numbers and "28A" in numbers and "91" in numbers
    assert len(set(numbers)) == 101
    href = dict(titles)["15"].href
    assert href == "https://lawfilesext.leg.wa.gov/Law/RCW/RCW%20%2015%20%20TITLE/"


def test_the_root_of_the_other_code_lists_nothing():
    assert root_titles(_entries("rcw_root_listing"), "WAC") == []


def test_title_15_holds_its_digest_directory_and_both_15_14_and_15_140():
    contents = title_contents(_entries("rcw_title_15_listing"), "RCW", "15")
    assert contents.digest is not None
    assert contents.digest.name == "RCW  15   TITLE"
    chapters = [c for c, _ in contents.chapters]
    assert "15.14" in chapters and "15.140" in chapters
    assert chapters[0] == "15.04"
    assert len(chapters) == len(set(chapters))
    assert contents.ignored == ()


def test_wac_title_314_lists_42_chapters():
    contents = title_contents(_entries("wac_title_314_listing"), "WAC", "314")
    assert contents.digest is not None
    assert len(contents.chapters) == 42
    assert contents.chapters[0][0] == "314-01"


def test_a_chapter_of_another_title_is_ignored_not_adopted():
    entries = [
        ListingEntry("RCW  16 . 04  CHAPTER", f"{ROOT}x/", "2024-07-12T08:13", None, True),
        ListingEntry("RCW  15 . 04  CHAPTER", f"{ROOT}y/", "2024-07-12T08:13", None, True),
        ListingEntry("notes.txt", f"{ROOT}z", "2024-07-12T08:13", 10, False),
    ]
    contents = title_contents(entries, "RCW", "15")
    assert contents.digest is None
    assert [c for c, _ in contents.chapters] == ["15.04"]
    assert contents.ignored == ("RCW  16 . 04  CHAPTER", "notes.txt")


def test_a_number_listed_twice_is_one_title_or_chapter():
    """PR B review: two directory names can read as one number (the spacing is never read);
    the first stands, so a snapshot counts the title once and stages each chapter once."""
    root = [
        ListingEntry("RCW  9A  TITLE", f"{ROOT}a/", "2024-07-12T08:13", None, True),
        ListingEntry("RCW 9A TITLE", f"{ROOT}b/", "2024-07-12T08:13", None, True),
    ]
    assert [(t, e.href) for t, e in root_titles(root, "RCW")] == [("9A", f"{ROOT}a/")]
    title = [
        ListingEntry("RCW  15 . 04  CHAPTER", f"{ROOT}x/", "2024-07-12T08:13", None, True),
        ListingEntry("RCW 15.04 CHAPTER", f"{ROOT}y/", "2024-07-12T08:13", None, True),
    ]
    contents = title_contents(title, "RCW", "15")
    assert [(c, e.href) for c, e in contents.chapters] == [("15.04", f"{ROOT}x/")]
    assert contents.ignored == ("RCW 15.04 CHAPTER",)


def test_the_digest_url_is_the_directory_href_plus_its_own_name():
    contents = title_contents(_entries("rcw_title_15_listing"), "RCW", "15")
    assert digest_url(contents.digest) == ocr_url("rcw_title_15_file")
    chapter = dict(contents.chapters)["15.140"]
    assert digest_url(chapter) == ocr_url("rcw_chapter_15_140_file")
    wac = dict(title_contents(_entries("wac_title_314_listing"), "WAC", "314").chapters)
    assert digest_url(wac["314-55"]) == ocr_url("wac_chapter_314_55_file")


def test_69_50_lists_133_sections_and_drops_six_article_markers():
    contents = chapter_contents(_entries("rcw_chapter_69_50_listing"), "RCW", "69.50")
    cites = [c for c, _ in contents.sections]
    assert contents.unread == ()
    assert len(cites) == 133
    assert "69.50.401" in cites and "69.50.4011" in cites and "69.50.4018" in cites
    assert not any(c.endswith("999") for c in cites)


def test_a_chapter_listing_keeps_hyphenated_sections():
    """Title 62A cites 62A.1-101 (#761). Its listings are not held yet, so the names here are
    the other titles' padding around that cite."""
    names = [
        "RCW  62A.  1  CHAPTER.htm",
        "RCW  62A.  1 -101.htm",
        "RCW  62A. 10 -101.htm",
        "RCW  62A.  1 -100999.htm",
    ]
    entries = [ListingEntry(n, f"{ROOT}{n}", "2026-07-16T05:29", 1, False) for n in names]
    contents = chapter_contents(entries, "RCW", "62A.1")
    assert [c for c, _ in contents.sections] == ["62A.1-101"]
    assert contents.unread == ("RCW  62A. 10 -101.htm",), "another chapter's file is said, not lost"


@pytest.mark.parametrize(
    ("name", "chapter", "count"),
    [
        ("wac_chapter_296_17_listing", "296-17", 59),
        ("wac_chapter_308_14_listing", "308-14", 10),
        ("wac_chapter_314_55_listing", "314-55", 85),
    ],
)
def test_a_wac_chapter_lists_its_sections_and_nothing_unread(name, chapter, count):
    """#762's audit: a file per section, the chapter's own digest beside them, no markers."""
    contents = chapter_contents(_entries(name), "WAC", chapter)
    assert (len(contents.sections), contents.unread) == (count, ())


def test_a_second_file_for_one_section_is_unread_never_mixed_with_the_first():
    names = ["WAC 314 - 55 -083.htm", "WAC 314 - 55 - 083.htm", "WAC 314 - 55 -083.pdf"]
    entries = [ListingEntry(n, f"{ROOT}{n}", "2026-07-16T05:29", 1, False) for n in names]
    contents = chapter_contents(entries, "WAC", "314-55")
    assert [e.name for _, e in contents.sections] == names[:1]
    assert contents.unread == tuple(names[1:])


@pytest.mark.parametrize(
    ("listing", "chapter", "cite", "file"),
    [
        ("wac_chapter_314_55_listing", "314-55", "314-55-083", "wac_section_314_55_083"),
        ("wac_chapter_308_14_listing", "308-14", "308-14-200", "wac_section_308_14_200"),
    ],
)
def test_a_listed_date_is_read_at_the_offset_of_the_day_it_was_asked(listing, chapter, cite, file):
    """The server prints every file's time at today's UTC offset, not that day's (#762's audit):
    314-55-083 changed on 2024-10-09 16:56Z, in summer time, and a December listing says 08:56."""
    entry = dict(chapter_contents(_entries(listing), "WAC", chapter).sections)[cite]
    served = parsedate_to_datetime(ocr_header(file, "last-modified"))
    assert listed_at(entry.modified, "2026-12-29T00:23:00.000000Z") == served.replace(second=0)


def test_the_same_file_listed_before_and_after_the_clocks_change_has_one_date():
    winter = listed_at("2024-10-09T08:56", "2027-03-14T09:59:00.000000Z")
    summer = listed_at("2024-10-09T09:56", "2027-03-14T10:00:00.000000Z")
    assert winter == summer == datetime(2024, 10, 9, 16, 56, tzinfo=UTC)


@pytest.mark.parametrize(
    "wire",
    [b"", b"<html><body>Server Error</body></html>", b"<pre>nothing here</pre>"],
)
def test_a_page_that_is_not_a_listing_is_refused(wire):
    with pytest.raises(UnreadableListing):
        parse_listing(wire, ROOT)


def test_an_empty_directory_is_a_listing_with_no_entries():
    wire = b'<pre><A HREF="/Law/">[To Parent Directory]</A><br><br></pre>'
    assert parse_listing(wire, ROOT) == []


def test_an_href_off_the_file_server_is_refused():
    wire = (
        b'<pre><A HREF="/Law/">[To Parent Directory]</A><br><br>'
        b" 7/12/2024  8:13 AM        &lt;dir&gt; "
        b'<A HREF="https://app.leg.wa.gov/x/">RCW  15  TITLE</A><br></pre>'
    )
    with pytest.raises(UnreadableListing):
        parse_listing(wire, ROOT)


def test_a_marker_named_as_a_subcaption_is_no_section() -> None:
    """Chapters 4-30 and 16-19 name their headings so, met on the first live run (#762). A section
    numbered with 999s of its own is still one."""

    def entry(section: str) -> ListingEntry:
        name = f"WAC  16 - 19 -{section}.htm"
        return ListingEntry(name=name, href="u", modified="m", size=1, is_dir=False)

    listed = [entry(n) for n in ("009999 SUBCAPTION", "099999", "010", "9999", "64999", "99902")]
    contents = chapter_contents(listed, "WAC", "16-19")
    cites = [cite for cite, _entry in contents.sections]
    assert cites == ["16-19-010", "16-19-9999", "16-19-64999", "16-19-99902"]
    assert contents.unread == ()
