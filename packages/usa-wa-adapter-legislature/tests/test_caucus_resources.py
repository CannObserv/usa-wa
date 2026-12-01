"""Caucus Committee-on-Committees resource ids and the capture cycle (#647)."""

from __future__ import annotations

from datetime import date

import pytest

from usa_wa_adapter_legislature.caucus.resources import (
    CYCLE_2027_28,
    CaptureCycle,
    CocResource,
    coc_resource_id,
    document_path,
    parse_coc_resource_id,
)

SHA = "39866ab3cefc5684c59f81c7d4a36157a0108e77e59e746d6a04853c726f5aa2"
SDC_2027 = (
    "https://senatedemocrats.wa.gov/wp-content/uploads/2026/11/StandingCommitteeMembership2027.pdf"
)


class TestResourceId:
    def test_shape(self) -> None:
        rid = coc_resource_id("2027-28", date(2026, 12, 1), SHA, document_path(SDC_2027))
        assert rid == (
            "coc:2027-28:2026-12-01:39866ab3cefc:"
            "wp-content/uploads/2026/11/StandingCommitteeMembership2027.pdf"
        )

    def test_round_trip(self) -> None:
        rid = coc_resource_id("2027-28", date(2026, 12, 1), SHA, "blog/2026/12/10/a:b")
        assert parse_coc_resource_id(rid) == CocResource(
            biennium="2027-28",
            seen_on=date(2026, 12, 1),
            sha12="39866ab3cefc",
            document="blog/2026/12/10/a:b",
        )

    def test_a_revision_at_the_same_url_is_a_new_id(self) -> None:
        """The acceptance's premise: new bytes under one URL can never reuse the old id, on
        the same day or a later one."""
        path = document_path(SDC_2027)
        november = coc_resource_id("2027-28", date(2026, 11, 24), SHA, path)
        same_day = coc_resource_id("2027-28", date(2026, 11, 24), "ab" * 32, path)
        january = coc_resource_id("2027-28", date(2027, 1, 8), "ab" * 32, path)
        assert len({november, same_day, january}) == 3

    @pytest.mark.parametrize(
        "bad",
        ["legroster:2025-06-05", "coc:2027-28:2026-12-01:abc", "coc:2027-28:nope:39866ab3cefc:x"],
    )
    def test_parse_refuses_a_foreign_id(self, bad: str) -> None:
        with pytest.raises(ValueError):
            parse_coc_resource_id(bad)

    def test_a_short_digest_is_refused(self) -> None:
        with pytest.raises(ValueError):
            coc_resource_id("2027-28", date(2026, 12, 1), "abc", "x.pdf")


class TestDocumentPath:
    def test_a_direct_url_keeps_its_path(self) -> None:
        assert document_path(SDC_2027) == (
            "wp-content/uploads/2026/11/StandingCommitteeMembership2027.pdf"
        )

    def test_an_archive_copy_names_the_original(self) -> None:
        """The same document by any route is one document: an IA ``id_`` copy, a plain
        snapshot and the original share a path, so a digest seen by one is known to all."""
        original = "https://src.wastateleg.org/wp-content/uploads/2024/12/Final-List.pdf"
        for url in (
            original,
            f"https://web.archive.org/web/20241213042930id_/{original}",
            f"https://web.archive.org/web/20241213042930/{original}",
            "http://web.archive.org/web/20241213042930id_/http://src.wastateleg.org"
            "/wp-content/uploads/2024/12/Final-List.pdf",
        ):
            assert document_path(url) == "wp-content/uploads/2024/12/Final-List.pdf", url

    def test_a_post_permalink_drops_its_trailing_slash(self) -> None:
        url = "https://housedemocrats.wa.gov/blog/2025/01/10/dave-paul-elected-chair/"
        assert document_path(url) == "blog/2025/01/10/dave-paul-elected-chair"

    def test_a_query_only_address_keeps_its_query(self) -> None:
        assert document_path("https://housedemocrats.wa.gov/?p=51352") == "?p=51352"

    def test_an_address_with_no_document_is_refused(self) -> None:
        with pytest.raises(ValueError):
            document_path("https://housedemocrats.wa.gov/")


class TestCycle:
    def test_the_2027_28_cycle(self) -> None:
        assert CYCLE_2027_28.biennium == "2027-28"
        assert CYCLE_2027_28.opens == date(2026, 11, 1)
        assert CYCLE_2027_28.day_one == date(2027, 1, 11)

    @pytest.mark.parametrize(
        ("today", "is_open"),
        [
            (date(2026, 10, 31), True),
            (date(2026, 12, 1), True),
            (date(2027, 1, 11), True),
            (date(2027, 1, 12), False),
        ],
    )
    def test_the_recheck_runs_through_day_one(self, today: date, is_open: bool) -> None:
        assert CYCLE_2027_28.recheck_open(today) is is_open

    def test_window_membership_is_inclusive(self) -> None:
        cycle = CaptureCycle("2027-28", opens=date(2026, 11, 1), day_one=date(2027, 1, 11))
        assert cycle.in_window(date(2026, 11, 1))
        assert cycle.in_window(date(2027, 1, 11))
        assert not cycle.in_window(date(2026, 10, 31))
        assert not cycle.in_window(date(2027, 1, 12))

    def test_a_cycle_must_open_before_day_one(self) -> None:
        with pytest.raises(ValueError):
            CaptureCycle("2027-28", opens=date(2027, 1, 12), day_one=date(2027, 1, 11))

    def test_the_months_it_spans(self) -> None:
        assert CYCLE_2027_28.months() == [(2026, 11), (2026, 12), (2027, 1)]
