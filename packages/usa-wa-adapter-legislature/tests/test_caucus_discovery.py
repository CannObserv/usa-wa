"""Discovering caucus Committee-on-Committees documents by shape (#647).

The fixtures are trimmed from the live responses probed 2026-12-01 and from the #643
cassettes: real filenames and titles, synthetic surroundings.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from usa_wa_adapter_legislature.caucus.discovery import (
    ArchivedCopy,
    Document,
    FeedItem,
    UnreadableIndex,
    cdx_documents,
    chair_post,
    committee_shaped,
    feed_items,
    hdc_posts,
    ia_snapshot_url,
    media_documents,
)
from usa_wa_adapter_legislature.caucus.resources import CYCLE_2027_28

SDC = "https://senatedemocrats.wa.gov/wp-content/uploads"


class TestCommitteeShape:
    @pytest.mark.parametrize(
        "name",
        [
            "StandingCommitteeMembership2027.pdf",
            "2025-Cmtes_By-Cmte_Proposal-for-Floor.pdf",
            "2025-Cmtes_By-Cmte_January-Proposal_for-floorAWEdits.pdf",
            "SDCCommittees2017-1.pdf",
            "2021-COC-Committee-Leadership-Proposal.pdf",
            "SDC-2015-Leadership-and-Committees-FINAL.pdf",
            "Final-List-Committee-on-Committee-003.pdf",
            "2019-SRC-Committee-1.pdf",
            "HRCcommitteeappointments2021-updated.pdf",
            "21-22-HDC-committee-assignments-by-committee.pdf",
            "coc-2027.pdf",
        ],
    )
    def test_every_audited_filename_matches(self, name: str) -> None:
        assert committee_shaped(name)

    @pytest.mark.parametrize(
        "name",
        [
            "LeadershipList2025-3.pdf",
            "Tax-Menu-Post-session-version-FINAL-1.pdf",
            "HRC-LA-Contacts.pdf",
            "Highline-College-Campus-Maps.pdf",
            "cocoa-report.pdf",
        ],
    )
    def test_other_uploads_do_not(self, name: str) -> None:
        assert not committee_shaped(name)


def _media(url: str, when: str, title: str = "") -> dict:
    return {
        "id": 1,
        "date": when,
        "date_gmt": when,
        "title": {"rendered": title},
        "source_url": url,
        "mime_type": "application/pdf",
    }


class TestMediaDocuments:
    def test_the_2027_proposal_is_found(self) -> None:
        payload = [
            _media(
                f"{SDC}/2026/11/StandingCommitteeMembership2027.pdf",
                "2026-11-24T21:10:16",
                "StandingCommitteeMembership2027",
            ),
            _media(f"{SDC}/2026/11/LeadershipList2027.pdf", "2026-11-20T18:19:02"),
        ]
        assert media_documents(payload, CYCLE_2027_28) == [
            Document(
                url=f"{SDC}/2026/11/StandingCommitteeMembership2027.pdf",
                published=date(2026, 11, 24),
            )
        ]

    def test_a_title_can_carry_the_shape(self) -> None:
        """A filename the uploader left opaque still matches if its media title has the shape."""
        payload = [_media(f"{SDC}/2026/12/scan0001.pdf", "2026-12-02T10:00:00", "Committee list")]
        assert [d.url for d in media_documents(payload, CYCLE_2027_28)] == [
            f"{SDC}/2026/12/scan0001.pdf"
        ]

    def test_uploads_outside_the_window_are_not_this_cycles(self) -> None:
        payload = [
            _media(f"{SDC}/2024/11/2025-Cmtes_By-Cmte_Proposal.pdf", "2024-11-20T10:22:43"),
            _media(f"{SDC}/2027/02/Committee-update.pdf", "2027-02-01T10:00:00"),
        ]
        assert media_documents(payload, CYCLE_2027_28) == []

    def test_an_empty_library_is_readable(self) -> None:
        assert media_documents([], CYCLE_2027_28) == []

    @pytest.mark.parametrize(
        "payload",
        [
            {"code": "rest_forbidden"},
            "nope",
            [{"date": "2026-11-24T00:00:00"}],
            [{"source_url": 1}],
        ],
    )
    def test_an_unexpected_payload_is_unreadable(self, payload) -> None:
        with pytest.raises(UnreadableIndex):
            media_documents(payload, CYCLE_2027_28)


def _rss(*items: tuple[str, str, str]) -> str:
    body = "".join(
        f"<item><title>{title}</title><link>{link}</link><pubDate>{when}</pubDate>"
        "<description>…</description></item>"
        for title, link, when in items
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
        f"<title>Washington State House Democrats</title>{body}</channel></rss>"
    )


HDC = "https://housedemocrats.wa.gov/blog"


class TestFeed:
    def test_items_parse(self) -> None:
        xml = _rss(
            (
                "Rep. Mena Elected Chair of House State Government &amp;#038; Tribal Relations"
                " Committee  ",
                f"{HDC}/2024/12/12/rep-mena-elected-chair/",
                "Thu, 12 Dec 2024 18:00:00 +0000",
            )
        )
        [item] = feed_items(xml)
        assert item == FeedItem(
            title="Rep. Mena Elected Chair of House State Government & Tribal Relations Committee",
            link=f"{HDC}/2024/12/12/rep-mena-elected-chair/",
            published=datetime(2024, 12, 12, 18, 0, tzinfo=UTC),
        )

    def test_an_empty_channel_is_readable(self) -> None:
        assert feed_items(_rss()) == []

    @pytest.mark.parametrize(
        "text",
        [
            "<!DOCTYPE html><html><title>403 Access Forbidden</title></html>",
            "not xml",
            "<rss><channel><item><title>x</title></item></channel></rss>",
        ],
    )
    def test_anything_else_is_unreadable(self, text: str) -> None:
        with pytest.raises(UnreadableIndex):
            feed_items(text)


class TestChairPost:
    @pytest.mark.parametrize(
        "title",
        [
            "Rep. Mena Elected Chair of House State Government & Tribal Relations Committee",
            "Representative Kristine Reeves Elected to Chair House Agriculture & Natural "
            "Resources Committee",
            "Dave Paul elected chair of Postsecondary Education & Workforce Committee",
            "Rep. Ortiz-Self named chair of the Education Committee",
            "Representative Smith unanimously elected chair",
            "Rep. A named Chair-elect",
            # The 2027-28 cycle's three per-member posts, 2026-12-07 (#704).
            "Rep. Cortes elected to Chair new Business & Economic Development Committee",
            "Rep. Monica Jurado Stonier to chair House Education Committee when the 2027 "
            "legislative session opens January 11",
            "Ortiz-Self to Chair House Labor & Workplace Standards Committee",
        ],
    )
    def test_committee_chair_announcements_match(self, title: str) -> None:
        assert chair_post(title)

    @pytest.mark.parametrize(
        "title",
        [
            "Latino Democratic Caucus Chair Ortiz-Self Responds to Undocumented Immigrant Safety"
            " Concerns",
            "WA Legislative Black Caucus Welcomes New Members, Sets New Record, and Elects New "
            "Leadership",
            "House Budget Chair Rep. Timm Ormsby Statement on Gov. Inslee's Budget Proposal",
            "Thursday, January 16",
            "Rep. Adam Bernbaum Sworn-In for 24th LD",
            "Wheelchair access at the Capitol",
            # A caucus officer, not a committee one (blog/2024/01/10, #643 CDX cassette; #704).
            "Rep. Street elected Vice Chair of the House Democratic Caucus",
            "House Democrats elect new caucus leadership team",
            "Joint statement from chairs of members of color caucuses on rent stabilization",
            # "election" is not "elected" (CR 4).
            "Budget Chair Ormsby statement on election results",
        ],
    )
    def test_other_posts_do_not(self, title: str) -> None:
        assert not chair_post(title)


class TestSlatePost:
    """#704: the whole slate in one post, named for its committees' leadership. Its 2027-28
    subject, sent by email on 2026-12-07, has no ``chair`` word at all."""

    @pytest.mark.parametrize(
        "title",
        [
            "House Democrats name committee leadership for 2027-28",
            "House Democrats announce committee chairs",
            "Committee Leadership for the 2029-30 Biennium",
        ],
    )
    def test_slate_titles_match(self, title: str) -> None:
        assert chair_post(title)

    @pytest.mark.parametrize(
        "title",
        [
            "House Democrats elect caucus leadership for 2027",
            "Leadership statement on the budget",
            "Committee passes bill expanding dual-language education",
        ],
    )
    def test_leadership_or_committee_alone_does_not(self, title: str) -> None:
        assert not chair_post(title)


def _item(title: str, when: datetime, slug: str = "x") -> FeedItem:
    return FeedItem(title=title, link=f"{HDC}/{when:%Y/%m/%d}/{slug}/", published=when)


class TestHdcPosts:
    def test_matches_inside_the_window(self) -> None:
        inside = _item("Rep. A elected chair of B Committee", datetime(2026, 12, 10, tzinfo=UTC))
        clip = _item("Thursday, December 10", datetime(2026, 12, 10, tzinfo=UTC))
        old = _item("Rep. C elected chair of D Committee", datetime(2024, 12, 12, tzinfo=UTC))

        matches, reached_start = hdc_posts([inside, clip, old], CYCLE_2027_28)

        assert matches == [Document(url=inside.link, published=date(2026, 12, 10))]
        assert reached_start

    def test_a_page_wholly_inside_the_window_has_not_reached_its_start(self) -> None:
        clip = _item("Monday, November 30", datetime(2026, 11, 30, tzinfo=UTC))
        assert hdc_posts([clip], CYCLE_2027_28) == ([], False)

    def test_an_empty_page_has_reached_the_end(self) -> None:
        assert hdc_posts([], CYCLE_2027_28) == ([], True)


def _cdx(*rows: list[str]) -> list[list[str]]:
    return [["timestamp", "original", "statuscode", "mimetype", "digest"], *rows]


SRC = "https://src.wastateleg.org/wp-content/uploads"


class TestCdx:
    def test_the_earliest_capture_of_each_revision(self) -> None:
        doc = f"{SRC}/2026/12/Final-List-Committee-on-Committee.pdf"
        rows = _cdx(
            ["20261215000000", doc, "200", "application/pdf", "AAAA"],
            ["20261212000000", doc, "200", "application/pdf", "AAAA"],
            ["20270106000000", doc, "200", "application/pdf", "BBBB"],
            ["20261213000000", doc.replace("https", "http"), "200", "application/pdf", "AAAA"],
        )
        assert cdx_documents(rows, CYCLE_2027_28) == [
            ArchivedCopy(original=doc, timestamp="20261212000000", ia_digest="AAAA"),
            ArchivedCopy(original=doc, timestamp="20270106000000", ia_digest="BBBB"),
        ]

    def test_by_shape_and_upload_month(self) -> None:
        rows = _cdx(
            ["20261117054230", f"{SRC}/2026/03/Tax-Menu-1.pdf", "200", "application/pdf", "A"],
            [
                "20241213042930",
                f"{SRC}/2024/12/Final-List-Committee-on-Committee-003.pdf",
                "200",
                "application/pdf",
                "B",
            ],
            ["20261202000000", f"{SRC}/2026/12/Committee-Assignments.pdf", "404", "text/html", "C"],
            [
                "20261202000000",
                f"{SRC}/2026/12/Committee-Assignments.pdf",
                "200",
                "application/pdf",
                "D",
            ],
        )
        assert [c.ia_digest for c in cdx_documents(rows, CYCLE_2027_28)] == ["D"]

    def test_no_captures_is_readable(self) -> None:
        assert cdx_documents([], CYCLE_2027_28) == []
        assert cdx_documents(_cdx(), CYCLE_2027_28) == []

    @pytest.mark.parametrize("payload", [{"error": "x"}, [["timestamp"], ["1"]], "nope"])
    def test_an_unexpected_payload_is_unreadable(self, payload) -> None:
        with pytest.raises(UnreadableIndex):
            cdx_documents(payload, CYCLE_2027_28)

    def test_the_snapshot_url_asks_for_the_original_bytes(self) -> None:
        copy = ArchivedCopy(
            original=f"{SRC}/2026/12/a.pdf", timestamp="20261212000000", ia_digest="A"
        )
        assert ia_snapshot_url(copy) == (
            f"https://web.archive.org/web/20261212000000id_/{SRC}/2026/12/a.pdf"
        )
        assert copy.captured_on == date(2026, 12, 12)
