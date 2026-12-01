"""Caucus Source provisioning (#647): get-or-create one ``usa_wa_caucus_*`` row per caucus.

Four rows, not one: each caucus is its own publisher, reached its own way, with its own
coverage (see :mod:`~usa_wa_adapter_legislature.caucus.coverage`). ``kind="document"`` like
the roster PDF: these are published documents, not an API.

``reliability`` is 0.5. A proposal is evidence of intent only: the 2025 Senate Democrats'
Agriculture chair changed between the November proposal and the January revision, and
nothing certifies a caucus document (#643 § Stages).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import partial

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from clearinghouse_core.jurisdictions import Jurisdiction
from clearinghouse_core.source_coverage import seed_source_coverage
from clearinghouse_core.sources import RetentionPolicy, Source
from usa_wa_adapter_legislature.caucus.coverage import CAUCUS_COVERAGE, CAUCUSES, Caucus


async def get_or_create_caucus_source(
    session: AsyncSession, jurisdiction: Jurisdiction, caucus: Caucus
) -> Source:
    """Get-or-create ``caucus``'s :class:`Source` (idempotent), reconciling its claims on
    both paths like every sibling provisioner."""
    claims = CAUCUS_COVERAGE[caucus.slug]
    existing = (
        await session.execute(select(Source).where(Source.slug == caucus.slug))
    ).scalar_one_or_none()
    if existing is not None:
        await seed_source_coverage(session, existing, claims)
        return existing
    row = Source(
        jurisdiction_id=jurisdiction.id,
        name=f"WA Legislature — {caucus.name}, Committee on Committees proposals",
        slug=caucus.slug,
        kind="document",
        base_url=caucus.site,
        reliability=0.5,
        # A run re-checks daily, but a revision's bytes are never superseded in place.
        cache_ttl_days=1,
        # Past proposals survive two to seven bienniums upstream (#643): ours is the record.
        retention_policy=RetentionPolicy.archival,
    )
    session.add(row)
    await session.flush()
    await seed_source_coverage(session, row, claims)
    return row


#: One ``(session, jurisdiction) -> Source`` per caucus, the shape the nightly's coverage
#: reconcile (:mod:`usa_wa_pipeline.coverage_seed`) calls.
CAUCUS_PROVISIONERS: tuple[Callable[[AsyncSession, Jurisdiction], Awaitable[Source]], ...] = tuple(
    partial(get_or_create_caucus_source, caucus=caucus) for caucus in CAUCUSES
)
