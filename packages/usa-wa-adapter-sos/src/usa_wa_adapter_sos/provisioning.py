"""Source provisioning for the SOS adapter — get-or-create the SOS Source rows.

The votewa sibling of :mod:`usa_wa_adapter_pdc.provisioning`, called nightly by
``usa_wa_pipeline.coverage_seed`` for the ``usa_wa_sos`` and ``usa_wa_sos_results`` REST
:class:`Source` rows, the ``usa_wa_sos_results_archive`` document row (#638), and their
coverage claims. The ``usa-wa`` Jurisdiction resolve stays
generic — :func:`usa_wa_common.jurisdiction.resolve_jurisdiction`.

``usa_wa_sos`` outlives its harvest (#333): no code fetches votewa now, but the row and its
claims keep the 2020-on retirement an answer ``/sources`` can give.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from clearinghouse_core.jurisdictions import Jurisdiction
from clearinghouse_core.source_coverage import seed_source_coverage
from clearinghouse_core.sources import RetentionPolicy, Source
from usa_wa_adapter_sos.archive.transport import ARCHIVE_LANDING_URL
from usa_wa_adapter_sos.coverage import (
    SOS_FILINGS_COVERAGE,
    SOS_FILINGS_SOURCE_SLUG,
    SOS_RESULTS_ARCHIVE_COVERAGE,
    SOS_RESULTS_ARCHIVE_SOURCE_SLUG,
    SOS_RESULTS_COVERAGE,
    SOS_RESULTS_SOURCE_SLUG,
)
from usa_wa_adapter_sos.results.transport import RESULTS_BASE_URL

#: The votewa election-data host the retired filings source read (#333). It lived on the
#: deleted filings transport; the Source row still names it.
VOTEWA_BASE_URL = "https://eledataweb.votewa.gov"


async def get_or_create_source(session: AsyncSession, jurisdiction: Jurisdiction) -> Source:
    """Get-or-create the ``usa_wa_sos`` REST :class:`Source` (idempotent).

    Seeds this feed's declared coverage claims (#180) on both paths — including the ``absent``
    2020-onward claim, so the Power BI retirement is a queryable fact rather than prose. See
    :func:`usa_wa_adapter_legislature.provisioning.get_or_create_source` for why both paths.
    """
    existing = (
        await session.execute(select(Source).where(Source.slug == SOS_FILINGS_SOURCE_SLUG))
    ).scalar_one_or_none()
    if existing is not None:
        await seed_source_coverage(session, existing, SOS_FILINGS_COVERAGE)
        return existing
    row = Source(
        jurisdiction_id=jurisdiction.id,
        name="WA Secretary of State (votewa)",
        slug=SOS_FILINGS_SOURCE_SLUG,
        kind="rest",
        base_url=VOTEWA_BASE_URL,
        reliability=1.0,
        cache_ttl_days=1,
        # The archived filing CSV (#54) is a long-lived provenance record, not an operational
        # cache — exempt from any future GC.
        retention_policy=RetentionPolicy.archival,
    )
    session.add(row)
    await session.flush()
    await seed_source_coverage(session, row, SOS_FILINGS_COVERAGE)
    return row


async def get_or_create_results_source(session: AsyncSession, jurisdiction: Jurisdiction) -> Source:
    """Get-or-create the ``usa_wa_sos_results`` REST :class:`Source` (idempotent) — the results
    source's own provenance root, distinct from the filings ``usa_wa_sos`` Source (#101).

    Seeds this feed's declared coverage claims (#180) on both paths.
    """
    existing = (
        await session.execute(select(Source).where(Source.slug == SOS_RESULTS_SOURCE_SLUG))
    ).scalar_one_or_none()
    if existing is not None:
        await seed_source_coverage(session, existing, SOS_RESULTS_COVERAGE)
        return existing
    row = Source(
        jurisdiction_id=jurisdiction.id,
        name="WA Secretary of State (election results)",
        slug=SOS_RESULTS_SOURCE_SLUG,
        kind="rest",
        base_url=RESULTS_BASE_URL,
        reliability=1.0,
        cache_ttl_days=1,
        retention_policy=RetentionPolicy.archival,
    )
    session.add(row)
    await session.flush()
    await seed_source_coverage(session, row, SOS_RESULTS_COVERAGE)
    return row


async def get_or_create_results_archive_source(
    session: AsyncSession, jurisdiction: Jurisdiction
) -> Source:
    """Get-or-create the ``usa_wa_sos_results_archive`` :class:`Source` (idempotent, #638).

    ``kind="document"``, as the roster PDF's: one published workbook, not a queryable feed.
    ``base_url`` is the landing page the href is resolved from, since the workbook's own path
    moves with each upload. Seeds the #585 claims on both paths.
    """
    existing = (
        await session.execute(select(Source).where(Source.slug == SOS_RESULTS_ARCHIVE_SOURCE_SLUG))
    ).scalar_one_or_none()
    if existing is not None:
        await seed_source_coverage(session, existing, SOS_RESULTS_ARCHIVE_COVERAGE)
        return existing
    row = Source(
        jurisdiction_id=jurisdiction.id,
        name="WA Secretary of State (election results archive, 1910-2006)",
        slug=SOS_RESULTS_ARCHIVE_SOURCE_SLUG,
        kind="document",
        base_url=ARCHIVE_LANDING_URL,
        reliability=1.0,
        # The monthly re-check's cadence: a closed archive, re-checked, never refreshed.
        cache_ttl_days=30,
        retention_policy=RetentionPolicy.archival,
    )
    session.add(row)
    await session.flush()
    await seed_source_coverage(session, row, SOS_RESULTS_ARCHIVE_COVERAGE)
    return row
