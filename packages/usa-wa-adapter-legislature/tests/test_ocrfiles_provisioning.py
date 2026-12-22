"""OCR source provisioning (#761): one Source row per code, each with its claims."""

from __future__ import annotations

from sqlalchemy import select

from clearinghouse_core.source_coverage import SourceCoverage
from usa_wa_adapter_legislature.ocrfiles.coverage import (
    CODE,
    OCR_CODES,
    OCRFILES_COVERAGE,
    STATUTE,
)
from usa_wa_adapter_legislature.ocrfiles.provisioning import (
    OCRFILES_PROVISIONERS,
    get_or_create_ocr_source,
)

# The ``db`` marker is derived from the fixture closure (root conftest), not declared here.


async def _claims(db_session, source_id) -> list[SourceCoverage]:
    result = await db_session.execute(
        select(SourceCoverage).where(SourceCoverage.source_id == source_id)
    )
    return list(result.scalars().all())


class TestProvisioning:
    async def test_creates_the_source_once_and_seeds_its_claims(self, db_session, usa_wa) -> None:
        first = await get_or_create_ocr_source(db_session, usa_wa, STATUTE)
        second = await get_or_create_ocr_source(db_session, usa_wa, STATUTE)
        assert first.id == second.id
        assert first.slug == "usa_wa_ocr_statute"
        assert first.kind == "document"
        assert first.base_url == "https://lawfilesext.leg.wa.gov/Law/RCW/"
        assert first.retention_policy.name == "archival"
        claims = await _claims(db_session, first.id)
        assert sorted(c.dimension for c in claims) == ["currency", "index"]
        assert len(claims) == len(OCRFILES_COVERAGE[STATUTE.slug])

    async def test_the_code_source(self, db_session, usa_wa) -> None:
        code = await get_or_create_ocr_source(db_session, usa_wa, CODE)
        assert code.slug == "usa_wa_ocr_code"
        assert code.name == "WA Code Reviser — Washington Administrative Code"

    async def test_one_provisioner_per_code(self, db_session, usa_wa) -> None:
        slugs = [(await provision(db_session, usa_wa)).slug for provision in OCRFILES_PROVISIONERS]
        assert slugs == [c.slug for c in OCR_CODES]
