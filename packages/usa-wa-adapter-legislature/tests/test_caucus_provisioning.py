"""Caucus provisioning (#647): one Source row per caucus, each with its coverage claim."""

from __future__ import annotations

from sqlalchemy import select

from clearinghouse_core.source_coverage import SourceCoverage
from usa_wa_adapter_legislature.caucus.coverage import CAUCUSES, HRC, SDC
from usa_wa_adapter_legislature.caucus.provisioning import (
    CAUCUS_PROVISIONERS,
    get_or_create_caucus_source,
)

# The ``db`` marker is derived from the fixture closure (root conftest), not declared here.


class TestProvisioning:
    async def test_creates_the_source_once_and_seeds_coverage(self, db_session, usa_wa) -> None:
        first = await get_or_create_caucus_source(db_session, usa_wa, SDC)
        second = await get_or_create_caucus_source(db_session, usa_wa, SDC)
        assert first.id == second.id
        assert first.slug == "usa_wa_caucus_sdc"
        assert first.kind == "document"
        assert first.base_url == "https://senatedemocrats.wa.gov"
        assert first.retention_policy.name == "archival"
        claims = (
            (
                await db_session.execute(
                    select(SourceCoverage).where(SourceCoverage.source_id == first.id)
                )
            )
            .scalars()
            .all()
        )
        assert [(c.range_start, c.range_end, c.status) for c in claims] == [
            ("2027-28", "2027-28", "verified")
        ]

    async def test_one_provisioner_per_caucus(self, db_session, usa_wa) -> None:
        slugs = [(await provision(db_session, usa_wa)).slug for provision in CAUCUS_PROVISIONERS]
        assert slugs == [c.slug for c in CAUCUSES]

    async def test_a_blocked_site_is_still_its_own_source(self, db_session, usa_wa) -> None:
        hrc = await get_or_create_caucus_source(db_session, usa_wa, HRC)
        assert hrc.base_url == "https://houserepublicans.wa.gov"
