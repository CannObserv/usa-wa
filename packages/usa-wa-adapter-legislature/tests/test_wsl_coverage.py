"""WSL source coverage (#180) — the declared claims, and the constants derived from them."""

from __future__ import annotations

from sqlalchemy import select

from clearinghouse_core.source_coverage import CoverageStatus, SourceCoverage, claim_for
from usa_wa_adapter_legislature.amendments.passes import AMENDMENTS_FLOOR, DOCUMENTS_FLOOR
from usa_wa_adapter_legislature.coverage import (
    AMENDMENT_DOCUMENTS,
    AMENDMENTS,
    BILL_COMMITTEE_SPONSORS,
    BILL_DOCUMENTS,
    BILL_SPONSORS,
    COMMITTEE_MEMBERSHIP,
    COMMITTEE_MEMBERSHIP_COVERAGE,
    COMMITTEE_OFFICERS,
    COMMITTEE_OFFICERS_COVERAGE,
    LEGISLATION_BULK_SINCE,
    LEGISLATION_LIST,
    LEGISLATION_RECORD,
    LEGISLATION_STATUS_HISTORY,
    SPONSOR_ROSTER,
    SPONSOR_ROSTER_COVERAGE,
    WSL_COVERAGE,
)
from usa_wa_adapter_legislature.legislation.passes import LEGISLATION_FLOOR, STATUS_FLOOR
from usa_wa_adapter_legislature.provisioning import get_or_create_source


def test_one_wsl_source_publishes_two_dimensions_with_different_floors():
    """WSL serves ``GetSponsors`` from 1991-92 but ``GetCommitteeMembers`` only from 1999-00.
    A single per-source floor cannot say that; the ``dimension`` axis is what makes the two
    separately answerable instead of separately hardcoded."""
    assert SPONSOR_ROSTER_COVERAGE.range_start == "1991-92"
    assert COMMITTEE_MEMBERSHIP_COVERAGE.range_start == "1999-00"
    assert {c.dimension for c in WSL_COVERAGE} == {
        SPONSOR_ROSTER,
        COMMITTEE_MEMBERSHIP,
        COMMITTEE_OFFICERS,
        LEGISLATION_LIST,
        LEGISLATION_RECORD,
        LEGISLATION_BULK_SINCE,
        LEGISLATION_STATUS_HISTORY,
        BILL_SPONSORS,
        BILL_COMMITTEE_SPONSORS,
        AMENDMENTS,
        AMENDMENT_DOCUMENTS,
        BILL_DOCUMENTS,
    }


def test_the_legislation_claims_are_the_641_audit_s():
    """#641's CoverageClaim table, audited 2026-12-13; #28 settles the dimension names."""
    assert claim_for(WSL_COVERAGE, LEGISLATION_RECORD).range_start == "1991-92"
    assert claim_for(WSL_COVERAGE, LEGISLATION_BULK_SINCE).range_start == "2023-24"
    status = claim_for(WSL_COVERAGE, LEGISLATION_STATUS_HISTORY)
    assert (status.range_start, status.status) == ("2001-02", CoverageStatus.verified)
    gap = claim_for(WSL_COVERAGE, LEGISLATION_STATUS_HISTORY, status=CoverageStatus.absent)
    assert (gap.range_start, gap.range_end) == ("1991-92", "1999-00")
    committee = claim_for(WSL_COVERAGE, BILL_COMMITTEE_SPONSORS, status=CoverageStatus.assumed)
    assert (committee.range_start, committee.range_end) == ("1991-92", "2023-24")


def test_the_backfill_s_floors_are_the_claims():
    """The floors the passes ask from are derived, never declared twice (#180)."""
    assert LEGISLATION_FLOOR == claim_for(WSL_COVERAGE, LEGISLATION_RECORD).range_start
    assert STATUS_FLOOR == claim_for(WSL_COVERAGE, LEGISLATION_STATUS_HISTORY).range_start


def test_the_amendment_claims_are_the_719_audit_s():
    """#719's CoverageClaim table, audited 2026-12-18."""
    served = claim_for(WSL_COVERAGE, AMENDMENTS)
    assert (served.range_start, served.range_end, served.status) == (
        "2003",
        None,
        CoverageStatus.verified,
    )
    empty = claim_for(WSL_COVERAGE, AMENDMENTS, status=CoverageStatus.absent)
    assert (empty.range_start, empty.range_end) == ("2001", "2002")
    documents = claim_for(WSL_COVERAGE, AMENDMENT_DOCUMENTS)
    assert (documents.range_start, documents.status) == ("1991-92", CoverageStatus.verified)


def test_the_bill_document_claims_say_which_lists_answered():
    """#748: 2021-22, 2025-26 and 2027-28 answered; older ones are files seen on the server,
    whose lists were never asked."""
    served = claim_for(WSL_COVERAGE, BILL_DOCUMENTS, status=CoverageStatus.verified)
    assert (served.range_start, served.range_end) == ("2021-22", None)
    older = claim_for(WSL_COVERAGE, BILL_DOCUMENTS, status=CoverageStatus.assumed)
    assert (older.range_start, older.range_end) == ("1991-92", "2019-20")


def test_the_amendment_floors_are_the_claims():
    """The amendments start in 2003, so the document history the harvest asks for starts with
    2003's biennium, though the documents themselves go back to 1991-92."""
    assert AMENDMENTS_FLOOR == claim_for(WSL_COVERAGE, AMENDMENTS).floor_year == 2003
    assert DOCUMENTS_FLOOR == "2003-04"


def test_committee_officers_are_titled_from_2003_04():
    """#650: CommitteeActionService signers carry titles from 2003-04 (#643, #649's backfill);
    2001-02's 36 actions are untitled. Verified over every landed biennium by the build."""
    assert COMMITTEE_OFFICERS_COVERAGE.range_start == "2003-04"
    assert COMMITTEE_OFFICERS_COVERAGE.range_end is None
    assert COMMITTEE_OFFICERS_COVERAGE.status == CoverageStatus.verified


def test_the_membership_floor_is_declared_assumed_not_verified():
    """The audit's honest output: the sponsor floor carries a dated probe (2026-07-08, 1989-90
    faults), the membership floor is a "~1999-00" nobody dated. ``assumed`` says so rather than
    letting an unchecked bound pass as a checked one — which is the whole point of recording a
    status alongside the range."""
    assert SPONSOR_ROSTER_COVERAGE.status == CoverageStatus.verified
    assert COMMITTEE_MEMBERSHIP_COVERAGE.status == CoverageStatus.assumed


async def test_provisioning_seeds_the_claims(db_session, usa_wa):
    """Coverage rows exist as soon as the Source does — the ARCHITECTURE.md checklist step
    ("coverage rows must exist before an application builds on the feed") holds by construction
    rather than by remembering to run something."""
    source = await get_or_create_source(db_session, usa_wa)
    rows = (
        (
            await db_session.execute(
                select(SourceCoverage).where(SourceCoverage.source_id == source.id)
            )
        )
        .scalars()
        .all()
    )
    assert {(r.dimension, r.range_start, r.status) for r in rows} == {
        (c.dimension, c.range_start, c.status.value) for c in WSL_COVERAGE
    }


async def test_provisioning_seeds_on_an_existing_source_row(db_session, usa_wa):
    """A deployment whose Source rows predate #180 must still get its coverage — so the seed
    runs on the get path, not only the create path."""
    source = await get_or_create_source(db_session, usa_wa)
    await db_session.execute(
        SourceCoverage.__table__.delete().where(SourceCoverage.source_id == source.id)
    )
    await get_or_create_source(db_session, usa_wa)
    rows = (
        (
            await db_session.execute(
                select(SourceCoverage).where(SourceCoverage.source_id == source.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == len(WSL_COVERAGE)
