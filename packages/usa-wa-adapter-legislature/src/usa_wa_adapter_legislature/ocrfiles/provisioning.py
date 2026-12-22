"""OCR source provisioning (#761): one ``usa_wa_ocr_*`` row per code.

``kind="document"`` like the roster PDF and the journals: published files, not an API.
``reliability`` 1.0: the Code Reviser's own publication of the codes.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import partial

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from clearinghouse_core.jurisdictions import Jurisdiction
from clearinghouse_core.source_coverage import seed_source_coverage
from clearinghouse_core.sources import RetentionPolicy, Source
from usa_wa_adapter_legislature.ocrfiles.coverage import OCR_CODES, OCRFILES_COVERAGE, OcrCode


async def get_or_create_ocr_source(
    session: AsyncSession, jurisdiction: Jurisdiction, code: OcrCode
) -> Source:
    """Get-or-create ``code``'s :class:`Source` (idempotent), reconciling its claims on both
    paths like every sibling provisioner."""
    claims = OCRFILES_COVERAGE[code.slug]
    existing = (
        await session.execute(select(Source).where(Source.slug == code.slug))
    ).scalar_one_or_none()
    if existing is not None:
        await seed_source_coverage(session, existing, claims)
        return existing
    row = Source(
        jurisdiction_id=jurisdiction.id,
        name=f"WA Code Reviser — {code.name}",
        slug=code.slug,
        kind="document",
        base_url=code.root_url,
        reliability=1.0,
        # Probed daily by a conditional GET of the publish-info file.
        cache_ttl_days=1,
        # Every wire is the record a published row cites.
        retention_policy=RetentionPolicy.archival,
    )
    session.add(row)
    await session.flush()
    await seed_source_coverage(session, row, claims)
    return row


#: One ``(session, jurisdiction) -> Source`` per code, the shape the nightly's coverage
#: reconcile (:mod:`usa_wa_pipeline.coverage_seed`) calls.
OCRFILES_PROVISIONERS: tuple[Callable[[AsyncSession, Jurisdiction], Awaitable[Source]], ...] = (
    tuple(partial(get_or_create_ocr_source, code=code) for code in OCR_CODES)
)
