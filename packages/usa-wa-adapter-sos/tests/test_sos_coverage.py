"""SOS source coverage (#180) — the SOS feeds' claims, incl. the votewa 2020+ gap and the
1910–2006 results archive's per-chamber spans (#638)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from clearinghouse_core.source_coverage import CoverageStatus, SourceCoverage, claim_for, known_gaps
from usa_wa_adapter_sos.coverage import (
    HOUSE_GENERAL,
    HOUSE_GENERAL_AT_LARGE,
    PRIMARY,
    SENATE_GENERAL,
    SOS_FILINGS_COVERAGE,
    SOS_FILINGS_ELECTION_YEARS,
    SOS_FILINGS_RETIRED,
    SOS_RESULTS_ARCHIVE_COVERAGE,
    SOS_RESULTS_ARCHIVE_SOURCE_SLUG,
    SOS_RESULTS_COVERAGE,
    SOS_RESULTS_ELECTION_YEARS,
)
from usa_wa_adapter_sos.provisioning import (
    get_or_create_results_archive_source,
    get_or_create_results_source,
    get_or_create_source,
)
from usa_wa_common.jurisdiction import resolve_jurisdiction


def test_the_votewa_retirement_is_an_absent_claim_not_prose():
    """The load-bearing fact that votewa retired ``ExportToExcel`` to Power BI after the 2018
    general lived only as a sentence in docs/ARCHITECTURE.md. It is now a row: the served span
    is ``verified`` 2008–2018, and 2020-onward is ``absent`` — a known gap stated as a fact,
    which is what lets a builder distinguish "no data" from "not looked"."""
    assert SOS_FILINGS_ELECTION_YEARS.status == CoverageStatus.verified
    assert (SOS_FILINGS_ELECTION_YEARS.range_start, SOS_FILINGS_ELECTION_YEARS.range_end) == (
        "2008",
        "2018",
    )
    assert SOS_FILINGS_RETIRED.status == CoverageStatus.absent
    assert SOS_FILINGS_RETIRED.range_start == "2020"
    assert SOS_FILINGS_RETIRED.range_end is None  # permanent — a closed archive, not an outage
    assert known_gaps(SOS_FILINGS_COVERAGE) == (SOS_FILINGS_RETIRED,)


def test_the_retired_feed_says_nothing_here_fetches_it():
    """#333: the harvest asked only for 2020-on years, inside the ``absent`` claim, and was
    retired rather than waived. The claims stay as the record of what the feed serves, and
    each says no harvest here reads it, so ``verified`` reads as the feed's span rather than
    as data held."""
    for claim in SOS_FILINGS_COVERAGE:
        assert "#333" in claim.notes
        assert "retired" in claim.notes


def test_the_results_feed_has_no_gap():
    """The second source exists precisely because it covers what filings cannot — the contrast
    the coverage table makes queryable instead of inferable from two docstrings."""
    assert SOS_RESULTS_ELECTION_YEARS.status == CoverageStatus.verified
    assert SOS_RESULTS_ELECTION_YEARS.range_end is None
    assert known_gaps(SOS_RESULTS_COVERAGE) == ()


async def test_provisioning_seeds_both_sos_feeds(db_session, usa_wa):
    jurisdiction = await resolve_jurisdiction(db_session)
    filings = await get_or_create_source(db_session, jurisdiction)
    results = await get_or_create_results_source(db_session, jurisdiction)

    async def _rows(source):
        return (
            (
                await db_session.execute(
                    select(SourceCoverage).where(SourceCoverage.source_id == source.id)
                )
            )
            .scalars()
            .all()
        )

    assert {(r.range_start, r.status) for r in await _rows(filings)} == {
        ("2008", "verified"),
        ("2020", "absent"),
    }
    assert {(r.range_start, r.status) for r in await _rows(results)} == {("2008", "verified")}


async def test_the_retired_source_row_keeps_its_votewa_base_url(db_session, usa_wa):
    """#333 deleted the filings transport that owned the votewa base URL; the Source row
    the API serves still names the host its claims describe."""
    jurisdiction = await resolve_jurisdiction(db_session)
    row = await get_or_create_source(db_session, jurisdiction)
    assert row.base_url == "https://eledataweb.votewa.gov"


def _span(dimension: str, status: CoverageStatus | None = None) -> tuple[str, str | None]:
    claim = claim_for(SOS_RESULTS_ARCHIVE_COVERAGE, dimension, status=status)
    return claim.range_start, claim.range_end


def test_the_archive_is_its_own_source():
    """#638: one slug per feed — the archive sits beside filings and results, never inside."""
    assert SOS_RESULTS_ARCHIVE_SOURCE_SLUG == "usa_wa_sos_results_archive"
    assert {c.source_slug for c in SOS_RESULTS_ARCHIVE_COVERAGE} == {
        SOS_RESULTS_ARCHIVE_SOURCE_SLUG
    }


@pytest.mark.parametrize(
    ("dimension", "served", "absent"),
    [
        (HOUSE_GENERAL, ("1966", "2006"), ("1910", "1912")),
        (HOUSE_GENERAL_AT_LARGE, ("1914", "1964"), None),
        (SENATE_GENERAL, ("1914", "2006"), ("1910", "1912")),
        (PRIMARY, ("1946", "2006"), ("1948", "1948")),
    ],
)
def test_each_archive_dimension_serves_one_span(dimension, served, absent):
    """The #585 audit's spans, one served claim per dimension so ``claim_for`` has one answer
    (#638): the House's Position-era and at-large-era generals are distinct dimensions, not
    two served claims on one."""
    assert _span(dimension) == served
    assert claim_for(SOS_RESULTS_ARCHIVE_COVERAGE, dimension).status == CoverageStatus.verified
    if absent is None:
        with pytest.raises(LookupError):
            claim_for(SOS_RESULTS_ARCHIVE_COVERAGE, dimension, status=CoverageStatus.absent)
    else:
        assert _span(dimension, CoverageStatus.absent) == absent


def test_the_thin_1910_senate_general_is_not_served():
    """No ``partial`` status exists, and a served 1910 would lower the floor to a year with 4
    of 22 districts. So 1910 sits in the absent claim, and its notes say it is partial."""
    gap = claim_for(SOS_RESULTS_ARCHIVE_COVERAGE, SENATE_GENERAL, status=CoverageStatus.absent)
    assert "partial" in gap.notes
    assert "4 of 22" in gap.notes


def test_every_archive_claim_cites_the_audit():
    for claim in SOS_RESULTS_ARCHIVE_COVERAGE:
        assert "#585" in claim.notes


async def test_provisioning_seeds_the_archive(db_session, usa_wa):
    jurisdiction = await resolve_jurisdiction(db_session)
    row = await get_or_create_results_archive_source(db_session, jurisdiction)
    again = await get_or_create_results_archive_source(db_session, jurisdiction)
    assert again.id == row.id
    assert row.slug == SOS_RESULTS_ARCHIVE_SOURCE_SLUG
    assert row.kind == "document"
    assert row.base_url.startswith("https://www.sos.wa.gov/")
    stored = (
        (await db_session.execute(select(SourceCoverage).where(SourceCoverage.source_id == row.id)))
        .scalars()
        .all()
    )
    assert {(r.dimension, r.range_start, r.status) for r in stored} == {
        (c.dimension, c.range_start, c.status.value) for c in SOS_RESULTS_ARCHIVE_COVERAGE
    }
