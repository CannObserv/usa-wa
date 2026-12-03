"""Directory and journal provisioning (#648): one Source row per feed, each with its claims."""

from __future__ import annotations

from sqlalchemy import select

from clearinghouse_core.source_coverage import SourceCoverage
from usa_wa_adapter_legislature.leg_documents.coverage import (
    DIRECTORY,
    FEEDS,
    JOURNAL,
    LEG_DOCUMENTS_COVERAGE,
)
from usa_wa_adapter_legislature.leg_documents.provisioning import (
    LEG_DOCUMENTS_PROVISIONERS,
    get_or_create_leg_document_source,
)

# The ``db`` marker is derived from the fixture closure (root conftest), not declared here.


async def _claims(db_session, source_id) -> list[SourceCoverage]:
    result = await db_session.execute(
        select(SourceCoverage).where(SourceCoverage.source_id == source_id)
    )
    return list(result.scalars().all())


class TestProvisioning:
    async def test_creates_the_source_once_and_seeds_every_claim(self, db_session, usa_wa) -> None:
        first = await get_or_create_leg_document_source(db_session, usa_wa, DIRECTORY)
        second = await get_or_create_leg_document_source(db_session, usa_wa, DIRECTORY)
        assert first.id == second.id
        assert first.slug == "usa_wa_legislature_directory"
        assert first.kind == "document"
        assert first.base_url == "https://leg.wa.gov/legislators/legislator-directories/"
        assert first.retention_policy.name == "archival"
        claims = await _claims(db_session, first.id)
        assert len(claims) == len(LEG_DOCUMENTS_COVERAGE[DIRECTORY.slug])
        assert {c.status for c in claims} == {"verified", "assumed", "absent"}

    async def test_the_journal_source(self, db_session, usa_wa) -> None:
        journal = await get_or_create_leg_document_source(db_session, usa_wa, JOURNAL)
        assert journal.slug == "usa_wa_legislature_journal"
        claims = await _claims(db_session, journal.id)
        # #675: 2025-26 parsed and verified; every later Journal assumed until measured
        assert sorted((c.range_start, c.range_end, c.status) for c in claims) == [
            ("2025-26", "2025-26", "verified"),
            ("2027-28", None, "assumed"),
        ]

    async def test_one_provisioner_per_feed(self, db_session, usa_wa) -> None:
        slugs = [
            (await provision(db_session, usa_wa)).slug for provision in LEG_DOCUMENTS_PROVISIONERS
        ]
        assert slugs == [f.slug for f in FEEDS]
