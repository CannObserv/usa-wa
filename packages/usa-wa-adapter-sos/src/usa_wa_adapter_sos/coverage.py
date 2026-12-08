"""SOS source coverage (#180) — the SOS feeds' ranges, including the votewa gap.

This is where ``status = absent`` earns the schema. The fact that SOS retired the votewa
``ExportToExcel`` export to Power BI after the 2018 general — the finding that moved the House
Position seat onto the results source (#101) and that #169 turned into a CLI ceiling — existed
only as prose in ``docs/ARCHITECTURE.md`` L100-105. Prose cannot answer "does any source cover
2020?", so the answer was rediscovered by running a harvest into an HTTP 500.

Declared here as **two** claims on one dimension: ``verified`` 2008–2018 (the span the feed
serves) and ``absent`` 2020–onward (the span it does not, permanently). A known gap stated as a
fact is what distinguishes *no data* from *not looked* — and it is queryable, so the
availability questions #140 (the Era A pre-2002 House Position gap) and #135 (biennium-rollover
readiness) work around by hand now have a table to land in.

The results feed carries the contrast: ``verified`` 2008-onward, no gap. That asymmetry is why
the House Position seat moved to results (#101), and it is now data rather than an inference
from two docstrings.

**The filings harvest is retired (#333).** The raw harvest that replaced the Postgres one
dropped its 2018 ceiling and asked only for 2020-on years, inside the ``absent`` claim, so it
never landed a wire. Nothing read the source, so it was retired rather than capped. The claims
stay, projected onto the ``usa_wa_sos`` Source row by :mod:`usa_wa_adapter_sos.provisioning`:
they still say what the feed serves, and that nothing here reads it.

**The results archive (#638)** is a third source: one SOS workbook of every legislative
election 1910–2006, audited in #585. Its claims are per chamber and election type, one served
claim per dimension so :func:`~clearinghouse_core.source_coverage.claim_for` has one answer on
each: the House's Position era (1966–) and its at-large era (1914–1964) are two dimensions,
because a Position read from an at-large year is the bug #230 guards against. There is no
``partial`` status, so the 1910 Senate general's 4 districts sit in the ``absent`` claim, named.

Pure Python. The raw harvests import the slugs; the bounds' last reader, the Postgres
harvests, went in #412. :mod:`usa_wa_adapter_sos.provisioning` projects the claims into
``clearinghouse_core.source_coverage``, and ``scripts/tests/test_source_slug_literals.py`` holds
each slug to this one definition.
"""

from __future__ import annotations

from datetime import date

from clearinghouse_core.source_coverage import CoverageClaim, CoverageStatus, claim_for

#: The filings source slug (votewa ``ExportToExcel`` candidate filings). Retired (#333): no
#: harvest reads it, and only its Source row and coverage claims remain.
SOS_FILINGS_SOURCE_SLUG = "usa_wa_sos"

#: The results source slug (``results.vote.wa.gov`` legislative election results; 2026+ from
#: the ``results.votewa.gov`` platform, #575).
SOS_RESULTS_SOURCE_SLUG = "usa_wa_sos_results"

#: The results-archive source slug: the SOS *Washington State Elections Results Archive*
#: workbook, every legislative election 1910–2006 (#585 audit, #638 Phase A).
SOS_RESULTS_ARCHIVE_SOURCE_SLUG = "usa_wa_sos_results_archive"

#: Cohorts keyed by general-election year — the dimension both SOS feeds publish on.
ELECTION_YEAR = "election_year"

#: The archive's dimensions (#638), each in election years. Even years only: the odd-year
#: specials are not claimed, because their Position labels are known-bad (#585 § Defects).
#: House generals that elect a numbered Position (1966 on).
HOUSE_GENERAL = "house_general"
#: House generals of the at-large era: ``Position #1`` is a pool placeholder, not a seat.
HOUSE_GENERAL_AT_LARGE = "house_general_at_large"
#: Senate generals.
SENATE_GENERAL = "senate_general"
#: Legislative primaries, both chambers: candidacy evidence, never a winner.
PRIMARY = "primary"

SOS_FILINGS_COVERAGE: tuple[CoverageClaim, ...] = (
    CoverageClaim(
        source_slug=SOS_FILINGS_SOURCE_SLUG,
        dimension=ELECTION_YEAR,
        range_start="2008",
        range_end="2018",
        status=CoverageStatus.verified,
        audited_at=date(2026, 8, 6),
        notes=(
            "Probed live 2026-08-06: electionDate=201811 returns 200 (consistent with the "
            "2026-07-18 audit at #101). Floor 2008 is the PDC winner floor this fills against "
            "— earlier years have no PDC cohort to join — rather than a probed feed bound. "
            "A CLOSED archive: the ceiling is the retirement below, not a moving edge. "
            "The harvest was retired in #333: this deployment holds no filings wire, so the "
            "claim records what the feed serves, not what is archived here."
        ),
    ),
    CoverageClaim(
        source_slug=SOS_FILINGS_SOURCE_SLUG,
        dimension=ELECTION_YEAR,
        range_start="2020",
        range_end=None,
        status=CoverageStatus.absent,
        audited_at=date(2026, 8, 6),
        notes=(
            "ABSENT, permanently: SOS retired the WhoFiled 'Export To Excel' control to Power "
            "BI after the 2018 general. electionDate=202011 returns HTTP 500 (probed live "
            "2026-08-06). Not an outage to retry — the export is gone. This is the claim that "
            "makes 'we have no 2020 filings' an answer rather than a silence; the House "
            "Position seat reads the results source for these years instead (#101). The "
            "harvest that kept asking for these years was retired in #333."
        ),
    ),
)

SOS_RESULTS_COVERAGE: tuple[CoverageClaim, ...] = (
    CoverageClaim(
        source_slug=SOS_RESULTS_SOURCE_SLUG,
        dimension=ELECTION_YEAR,
        range_start="2008",
        range_end=None,
        status=CoverageStatus.verified,
        audited_at=date(2026, 7, 24),
        notes=(
            "Probed at #106: every export index 2009→2025 exists, odd years included. Two odd "
            "years (2021, 2023) carry no Legislative CSV because no legislative race was held "
            "— an expected absence WITHIN the covered range, tallied by the harvest as "
            "cohorts_absent, not a coverage gap. Open-ended: the feed serves the current cycle, "
            "which is why the seat moved here from filings."
        ),
    ),
)

#: The #585 audit date: every archive claim was measured against the 2026-11-20 fetch
#: (sha256 ``6699e1c8…929f986``, unchanged since 2026-11-08).
_ARCHIVE_AUDITED = date(2026, 11, 20)


def _archive_claim(
    dimension: str, start: str, end: str, status: CoverageStatus, notes: str
) -> CoverageClaim:
    return CoverageClaim(
        source_slug=SOS_RESULTS_ARCHIVE_SOURCE_SLUG,
        dimension=dimension,
        range_start=start,
        range_end=end,
        status=status,
        audited_at=_ARCHIVE_AUDITED,
        notes=notes,
    )


#: A CLOSED archive: every ``range_end`` is fixed, and nothing after 2006 is in the file
#: (``usa_wa_sos_results`` serves 2008 on; the two never overlap).
SOS_RESULTS_ARCHIVE_COVERAGE: tuple[CoverageClaim, ...] = (
    _archive_claim(
        HOUSE_GENERAL,
        "1966",
        "2006",
        CoverageStatus.verified,
        "#585: 2,058 of 2,061 House races in the 21 even-year generals carry a Position and "
        "agree with all 262 comparable published Positions, with 0 ties. Position #3 is LD 42's "
        "third seat, 1966-1970. Odd-year specials are not claimed: 6 of 16 carry the wrong "
        "Position.",
    ),
    _archive_claim(
        HOUSE_GENERAL,
        "1910",
        "1912",
        CoverageStatus.absent,
        "#585: the 1910 and 1912 generals carry no House rows at all.",
    ),
    _archive_claim(
        HOUSE_GENERAL_AT_LARGE,
        "1914",
        "1964",
        CoverageStatus.verified,
        "#585: every even-year general 1914-1964 is present, but 'Position #1' is an at-large "
        "pool placeholder, not a seat: candidacy and votes, never a Position (see #230).",
    ),
    _archive_claim(
        SENATE_GENERAL,
        "1914",
        "2006",
        CoverageStatus.verified,
        "#585: every even-year general 1914-2006; for 1966-2006, 497 of 501 term-openers are "
        "on the ballot, with no ties. Known defects to guard on read: the 1983 repeat of 1982 "
        "and the 1996 LD 43 false winner.",
    ),
    _archive_claim(
        SENATE_GENERAL,
        "1910",
        "1912",
        CoverageStatus.absent,
        "#585: 1912 has no Senate rows. 1910 is partial (10 rows, 4 of 22 districts): there "
        "is no partial status, and serving it would put the floor on a year that is mostly "
        "missing.",
    ),
    _archive_claim(
        PRIMARY,
        "1946",
        "2006",
        CoverageStatus.verified,
        "#585: even-year primaries 1946-2006 for both chambers, as candidacy evidence only "
        "(the general decides the seat). 1948 is missing (the absent claim). Before 1946 the "
        "file holds 4 to 12 districts a year, which is not claimed.",
    ),
    _archive_claim(
        PRIMARY,
        "1948",
        "1948",
        CoverageStatus.absent,
        "#585: the 1948 primary has no legislative rows for either chamber.",
    ),
)

#: The filings feed's served span (2008–2018) — the #100 harvest's floor and, from #169 until
#: #412 deleted that harvest, its ceiling.
SOS_FILINGS_ELECTION_YEARS = claim_for(SOS_FILINGS_COVERAGE, ELECTION_YEAR)

#: The filings feed's known gap (2020–, permanent). The ``absent`` claim.
SOS_FILINGS_RETIRED = claim_for(SOS_FILINGS_COVERAGE, ELECTION_YEAR, status=CoverageStatus.absent)

#: The results feed's served span (2008–present) — the #101 harvest's floor.
SOS_RESULTS_ELECTION_YEARS = claim_for(SOS_RESULTS_COVERAGE, ELECTION_YEAR)
