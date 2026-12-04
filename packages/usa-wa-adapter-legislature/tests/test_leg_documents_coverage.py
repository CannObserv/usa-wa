"""The directory and journal sources' declarations (#648): #643's table, as edition presence."""

from __future__ import annotations

from clearinghouse_core.source_coverage import CoverageStatus, known_gaps
from usa_wa_adapter_legislature.leg_documents.coverage import (
    COMMITTEE_CHAIR,
    COMMITTEE_RANKING_MEMBER,
    COMMITTEE_VICE_CHAIR,
    DAY_ONE_COMMITTEE_OFFICERS,
    DIRECTORY,
    DIRECTORY_EDITION,
    FEED_BY_CODE,
    FEEDS,
    JOURNAL,
    LEG_DOCUMENTS_COVERAGE,
)
from usa_wa_adapter_legislature.leg_documents.resources import (
    DIRECTORY_RESOURCE_PREFIX,
    JOURNAL_RESOURCE_PREFIX,
)


def test_one_slug_per_feed() -> None:
    assert [f.slug for f in FEEDS] == [
        "usa_wa_legislature_directory",
        "usa_wa_legislature_journal",
    ]
    assert set(FEED_BY_CODE) == {"directory", "journal"}
    assert DIRECTORY.resource_prefix == DIRECTORY_RESOURCE_PREFIX
    assert JOURNAL.resource_prefix == JOURNAL_RESOURCE_PREFIX
    assert set(LEG_DOCUMENTS_COVERAGE) == {f.slug for f in FEEDS}


def test_every_index_is_on_leg_wa_gov() -> None:
    for feed in FEEDS:
        assert feed.index_urls
        assert all(u.startswith("https://leg.wa.gov/") for u in feed.index_urls)


def _served(slug: str, dimension: str) -> list[tuple[str, str | None]]:
    return [
        (c.range_start, c.range_end)
        for c in LEG_DOCUMENTS_COVERAGE[slug]
        if c.dimension == dimension and c.status != CoverageStatus.absent
    ]


def test_the_officer_floors_are_643s() -> None:
    """Chair 1929, vice chair 1935, ranking 1977-78 and 1981 on (#643 § Sources at a glance),
    each split at 1991, the year no edition holds, where #678's parse begins."""
    slug = DIRECTORY.slug
    assert _served(slug, COMMITTEE_CHAIR) == [("1929", "1990"), ("1992", "2025-26")]
    assert _served(slug, COMMITTEE_VICE_CHAIR) == [("1935", "1990"), ("1992", "2025-26")]
    assert _served(slug, COMMITTEE_RANKING_MEMBER) == [
        ("1977", "1978"),
        ("1981", "1990"),
        ("1992", "2025-26"),
    ]


def test_the_named_gaps_are_absent_claims() -> None:
    gaps = {
        (c.dimension, c.range_start) for c in known_gaps(LEG_DOCUMENTS_COVERAGE[DIRECTORY.slug])
    }
    missing = {"1931", "1945", "1953", "1991", "1994", "2024"}
    assert {year for dim, year in gaps if dim == DIRECTORY_EDITION} == missing
    assert (COMMITTEE_RANKING_MEMBER, "1979") in gaps


def test_directory_officer_claims_are_presence_until_parsed() -> None:
    """Keyword presence per edition, not parsed rows: assumed, and they say so, until the
    directories are parsed. #678 parsed the editions from 1992 (1991 has none): verified, with
    its counts; #681 parses the ones before."""
    officers = {COMMITTEE_CHAIR, COMMITTEE_VICE_CHAIR, COMMITTEE_RANKING_MEMBER}
    parsed = []
    for slug, claims in LEG_DOCUMENTS_COVERAGE.items():
        for claim in claims:
            assert claim.source_slug == slug
            if claim.dimension not in officers or claim.status == CoverageStatus.absent:
                continue
            if claim.range_start >= "1992":
                assert claim.status == CoverageStatus.verified
                assert "#678" in claim.notes and "32 editions" in claim.notes
                parsed.append(claim.dimension)
            else:
                assert claim.status == CoverageStatus.assumed
                assert "#650" in claim.notes and (claim.range_end or "") <= "1990"
    assert sorted(parsed) == sorted(officers)


def test_the_2025_journals_are_parsed_and_every_later_one_awaits_its_audit() -> None:
    """#675 parsed the 2025 day-one Journals, so that biennium is verified, with its counts.
    A later one is read by the same code and is assumed until its own parse is measured:
    archiving, or parsing unwatched, is not auditing (CR 12)."""
    parsed, later = LEG_DOCUMENTS_COVERAGE[JOURNAL.slug]
    assert {parsed.dimension, later.dimension} == {DAY_ONE_COMMITTEE_OFFICERS}
    assert (parsed.range_start, parsed.range_end) == ("2025-26", "2025-26")
    assert parsed.status == CoverageStatus.verified
    assert "138" in parsed.notes and "#675" in parsed.notes
    assert (later.range_start, later.range_end) == ("2027-28", None)
    assert later.status == CoverageStatus.assumed


def test_no_two_claims_share_a_key() -> None:
    """The coverage table's unique key is (source, dimension, range_start)."""
    keys = [
        (c.source_slug, c.dimension, c.range_start)
        for claims in LEG_DOCUMENTS_COVERAGE.values()
        for c in claims
    ]
    assert len(keys) == len(set(keys))
