"""Discovery by shape for the directories and the day-one journals (#648). Pure: no I/O."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
import yaml

from usa_wa_adapter_legislature.leg_documents.discovery import (
    UnreadableIndex,
    canonical_url,
    day_one_journals,
    directory_documents,
    directory_shaped,
    journal_stem_year,
    journal_year_pages,
    stated_feed,
)

REPO = Path(__file__).resolve().parents[3]
EVIDENCE = REPO / "docs/research/cassettes/643"
DIRECTORIES_INDEX = "https://leg.wa.gov/legislators/legislator-directories/"
JOURNALS = "https://leg.wa.gov/bills-meetings-and-session/session/session-documents/daily-journals"
SENATE_INDEX = f"{JOURNALS}/senate-daily-journals/"


@pytest.fixture(scope="module")
def directories_html() -> str:
    """The directory index page as #643 recorded it (2026-12-01)."""
    cassette = yaml.safe_load((EVIDENCE / "leg_legislator_directories.yaml").read_text())
    return cassette["interactions"][0]["response"]["body"]["string"]


@pytest.fixture(scope="module")
def oversize_directory_urls() -> set[str]:
    with (EVIDENCE / "OVERSIZE.tsv").open() as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))
    return {r["url"] for r in rows if r["name"].startswith("leg_tel_dir_")}


class TestDirectories:
    def test_finds_exactly_the_seventy_editions_the_audit_fetched(
        self, directories_html, oversize_directory_urls
    ) -> None:
        documents = directory_documents(directories_html, DIRECTORIES_INDEX)
        assert len(documents) == 70
        assert {d.url for d in documents} == oversize_directory_urls

    def test_skips_the_pictorial_directories_on_the_same_page(self, directories_html) -> None:
        stems = {d.stem for d in directory_documents(directories_html, DIRECTORIES_INDEX)}
        assert not any("session" in s or "pictorial" in s for s in stems)

    def test_survives_the_misspelled_filenames(self, directories_html) -> None:
        stems = {d.stem for d in directory_documents(directories_html, DIRECTORIES_INDEX)}
        assert {"1937-telphone-directory", "1977-79-1977-tellephone-directory"} <= stems

    def test_records_the_label_without_the_size(self, directories_html) -> None:
        by_stem = {d.stem: d for d in directory_documents(directories_html, DIRECTORIES_INDEX)}
        assert by_stem["1977-79-1978-telephone-directory"].label == (
            "1977 79 (1978) Telephone Directory"
        )
        assert by_stem["2025-26-committee-assignment-telephone-directory"].label == (
            "2025-26 Telephone Directory & Committee Assignments"
        )

    def test_a_void_element_inside_a_link_keeps_the_rest_of_its_label(self) -> None:
        """CR 11: an unclosed void element must not swallow the label's tail."""
        page = (
            '<a href="/media/x/1929-telephone-directory.pdf">1929<input type="hidden">'
            " Telephone Directory<hr></a>"
        )
        [doc] = directory_documents(page, DIRECTORIES_INDEX)
        assert doc.label == "1929 Telephone Directory"

    def test_a_new_media_key_and_a_new_edition_need_no_code_change(self) -> None:
        page = (
            '<ul><li><a href="/media/zzzzzzzz/'
            '2027-28-committee-assignment-telephone-directory.pdf">'
            "2027-28 Telephone Directory <span>(PDF 1 Megabytes)</span></a></li></ul>"
        )
        [doc] = directory_documents(page, DIRECTORIES_INDEX)
        assert doc.url == (
            "https://leg.wa.gov/media/zzzzzzzz/2027-28-committee-assignment-telephone-directory.pdf"
        )

    def test_an_http_href_is_canonicalised_not_skipped(self) -> None:
        """CR 10: one spelling per href, and no edition dropped for its scheme."""
        page = '<a href="http://leg.wa.gov/media/x/1929-telephone-directory.pdf">1929</a>'
        [doc] = directory_documents(page, DIRECTORIES_INDEX)
        assert doc.url == "https://leg.wa.gov/media/x/1929-telephone-directory.pdf"

    def test_a_page_with_no_directory_is_unreadable(self) -> None:
        """The shape is gone (a redesign, an error page): an operator condition."""
        with pytest.raises(UnreadableIndex):
            directory_documents("<html><a href='/media/x/45th-session-1977.pdf'>x</a>", "")

    @pytest.mark.parametrize(
        ("href", "shaped"),
        [
            ("/media/ciafahjr/1929-telephone-directory.pdf", True),
            ("/media/0pvgo5ic/2025-26-committee-assignment-telephone-directory.pdf", True),
            ("/media/x/2027-pictorial-directory.pdf", False),
            ("/media/x/68th-session-2023.pdf", False),
            ("/media/x/telephone-directory.pdf", False),
            ("/other/1929-telephone-directory.pdf", False),
            ("https://example.org/media/x/1929-telephone-directory.pdf", False),
        ],
    )
    def test_shape(self, href: str, shaped: bool) -> None:
        assert directory_shaped(f"https://leg.wa.gov{href}" if href[0] == "/" else href) is shaped


def _chamber_index(*years: int) -> str:
    rows = "".join(
        f'<tr data-title="{y} Senate daily journals"><td>'
        f'<a href="/bills-meetings-and-session/session/session-documents/daily-journals/'
        f'senate-daily-journals/{y}/">{y} Senate daily journals</a></td></tr>'
        for y in years
    )
    return f"<table><tbody>{rows}</tbody></table><a href='/studies-audits-and-reports/'>x</a>"


def _year_page(*hrefs: str) -> str:
    rows = "".join(
        f'<tr data-day="{i}"><td>Monday, January 13, 2025</td><td>'
        f'<a href="{h}" class="btn">Open/Download <i class="fa"></i></a></td></tr>'
        for i, h in enumerate(hrefs, 1)
    )
    return f"<table class='daily-journals'><tbody>{rows}</tbody></table>"


class TestJournals:
    def test_year_pages_are_found_by_shape_under_the_chamber_page(self) -> None:
        pages = journal_year_pages(_chamber_index(2027, 2026, 2025, 2005), SENATE_INDEX)
        assert pages[2025] == f"{SENATE_INDEX}2025/"
        assert sorted(pages) == [2005, 2025, 2026, 2027]

    def test_a_chamber_page_with_no_year_is_unreadable(self) -> None:
        with pytest.raises(UnreadableIndex):
            journal_year_pages("<a href='/studies-audits-and-reports/'>x</a>", SENATE_INDEX)

    def test_day_one_is_found_by_shape_and_year(self) -> None:
        page = _year_page(
            "/media/2mzngh1i/sj_25_001.pdf",
            "/media/dq1dnxz0/sj_25_002.pdf",
            "/media/x/sj_24_001.pdf",
        )
        [doc] = day_one_journals(page, f"{SENATE_INDEX}2025/", 2025)
        assert doc.url == "https://leg.wa.gov/media/2mzngh1i/sj_25_001.pdf"
        assert doc.stem == "sj_25_001"

    def test_both_chambers_letters(self) -> None:
        page = _year_page("/media/htfplhwl/hj_25_001.pdf")
        [doc] = day_one_journals(page, "https://leg.wa.gov/x/2025/", 2025)
        assert doc.stem == "hj_25_001"

    def test_a_year_page_without_day_one_yet_is_empty_not_unreadable(self) -> None:
        """2027's page can exist before its first journal is posted."""
        assert day_one_journals(_year_page(), "https://leg.wa.gov/x/2027/", 2027) == []


@pytest.mark.parametrize(
    ("stem", "yy"), [("sj_25_001", 25), ("hj_27_001", 27), ("sj_25_002", None), ("x", None)]
)
def test_journal_stem_year(stem: str, yy: int | None) -> None:
    assert journal_stem_year(stem) == yy


class TestStatedUrls:
    @pytest.mark.parametrize(
        ("url", "feed"),
        [
            ("https://leg.wa.gov/media/uvyisxpn/sj_25_001.pdf", "journal"),
            ("https://leg.wa.gov/media/xlacubwd/hj_25_001.pdf", "journal"),
            ("https://leg.wa.gov/media/ciafahjr/1929-telephone-directory.pdf", "directory"),
        ],
    )
    def test_a_stated_url_is_classified_by_its_shape(self, url: str, feed: str) -> None:
        assert stated_feed(url) == feed

    def test_an_http_stated_url_is_the_https_one(self) -> None:
        """CR 10: canonicalised, so it meets the recorded href rather than a second spelling."""
        assert canonical_url("http://leg.wa.gov/media/uvyisxpn/sj_25_001.pdf") == (
            "https://leg.wa.gov/media/uvyisxpn/sj_25_001.pdf"
        )
        assert stated_feed("http://leg.wa.gov/media/uvyisxpn/sj_25_001.pdf") == "journal"
        assert canonical_url("http://example.org/x") == "http://example.org/x"

    @pytest.mark.parametrize(
        "url",
        [
            "https://leg.wa.gov/media/gs1fmnen/sj_25_002.pdf",
            "https://leg.wa.gov/media/vj4dk1gk/1923housejournal.pdf",
            "https://web.archive.org/web/1id_/https://leg.wa.gov/media/x/sj_25_001.pdf",
            "http://leg.wa.gov.example.org/media/x/sj_25_001.pdf",
            "file:///etc/passwd",
        ],
    )
    def test_anything_else_is_refused(self, url: str) -> None:
        """Only this host's day-one journals and directories: the feeds' own shapes."""
        with pytest.raises(ValueError):
            stated_feed(url)
