"""Directory and journal Source provisioning (#648): one ``usa_wa_legislature_*`` row per feed.

Two rows, not one: each feed is its own document series, listed on its own pages, attesting its
own stage (see :mod:`~usa_wa_adapter_legislature.leg_documents.coverage`). ``kind="document"``
like the roster PDF: published editions, not an API. ``reliability`` 1.0: the Legislature's own
publications.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import partial

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from clearinghouse_core.jurisdictions import Jurisdiction
from clearinghouse_core.source_coverage import seed_source_coverage
from clearinghouse_core.sources import RetentionPolicy, Source
from usa_wa_adapter_legislature.leg_documents.coverage import FEEDS, LEG_DOCUMENTS_COVERAGE, Feed


async def get_or_create_leg_document_source(
    session: AsyncSession, jurisdiction: Jurisdiction, feed: Feed
) -> Source:
    """Get-or-create ``feed``'s :class:`Source` (idempotent), reconciling its claims on both
    paths like every sibling provisioner."""
    claims = LEG_DOCUMENTS_COVERAGE[feed.slug]
    existing = (
        await session.execute(select(Source).where(Source.slug == feed.slug))
    ).scalar_one_or_none()
    if existing is not None:
        await seed_source_coverage(session, existing, claims)
        return existing
    row = Source(
        jurisdiction_id=jurisdiction.id,
        name=f"WA Legislature — {feed.name}",
        slug=feed.slug,
        kind="document",
        base_url=feed.index_urls[0],
        reliability=1.0,
        # Re-checked monthly; an edition's bytes are never superseded in place.
        cache_ttl_days=30,
        # The archived edition is the provenance record each officer role will cite.
        retention_policy=RetentionPolicy.archival,
    )
    session.add(row)
    await session.flush()
    await seed_source_coverage(session, row, claims)
    return row


#: One ``(session, jurisdiction) -> Source`` per feed, the shape the nightly's coverage
#: reconcile (:mod:`usa_wa_pipeline.coverage_seed`) calls.
LEG_DOCUMENTS_PROVISIONERS: tuple[
    Callable[[AsyncSession, Jurisdiction], Awaitable[Source]], ...
] = tuple(partial(get_or_create_leg_document_source, feed=feed) for feed in FEEDS)
