"""The two OCR sources and their declared coverage (#761, the #180 pattern).

**One slug per code** (spec § Layering): the RCW (``statute``) and the WAC (``code``) differ in
cadence (the RCW changes a few times a year, the WAC with each twice-monthly WSR issue) and in
coverage. Resource ids carry the code's citation prefix, so the keys never collide.

**The claims are current state, from the first harvest forward** (spec § History): ``index``
(titles, chapters and sections with captions) and ``currency`` (each code's publication date).
Both are ``verified`` at the audit's date, which recorded both codes' wires: the publish-info
files, a listing and a digest of each (audit, fixtures 9-10). Archive history before the
first harvest is P5's, decided there (D3).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from clearinghouse_core.source_coverage import CoverageClaim, CoverageStatus
from usa_wa_adapter_legislature.ocrfiles.resources import RCW, WAC, publish_info_url, root_url

STATUTE_SOURCE_SLUG = "usa_wa_ocr_statute"
CODE_SOURCE_SLUG = "usa_wa_ocr_code"

#: Titles, chapters and sections, with their captions.
INDEX = "index"
#: The code's currency date (and, for the WAC, the WSR issue it is current through).
CURRENCY = "currency"

#: The audit of the file server (docs/research/2026-12-21-ocr-files-audit.md).
_AUDITED = date(2026, 12, 21)
#: Current state only, accumulating from the first harvest (spec § History).
_FIRST_HARVEST_YEAR = "2026"


@dataclass(frozen=True)
class OcrCode:
    """One codified corpus as a source."""

    #: The identifiers' word: ``statute`` (RCW) or ``code`` (WAC).
    key: str
    #: The citation prefix, as resource ids and dataset keys carry it: ``rcw`` or ``wac``.
    cite: str
    #: As the server and a citation print it: ``RCW`` or ``WAC``.
    label: str
    slug: str
    name: str

    @property
    def publish_url(self) -> str:
        """The code's publish-info file."""
        return publish_info_url(self.cite)

    @property
    def root_url(self) -> str:
        """The code's root listing."""
        return root_url(self.cite)


STATUTE = OcrCode("statute", RCW, "RCW", STATUTE_SOURCE_SLUG, "Revised Code of Washington")
CODE = OcrCode("code", WAC, "WAC", CODE_SOURCE_SLUG, "Washington Administrative Code")

OCR_CODES: tuple[OcrCode, ...] = (STATUTE, CODE)
OCR_CODE_BY_CITE: dict[str, OcrCode] = {c.cite: c for c in OCR_CODES}


def _claims(code: OcrCode, index_notes: str, currency_notes: str) -> tuple[CoverageClaim, ...]:
    return tuple(
        CoverageClaim(
            source_slug=code.slug,
            dimension=dimension,
            range_start=_FIRST_HARVEST_YEAR,
            range_end=None,
            status=CoverageStatus.verified,
            audited_at=_AUDITED,
            notes=notes,
        )
        for dimension, notes in ((INDEX, index_notes), (CURRENCY, currency_notes))
    )


OCRFILES_COVERAGE: dict[str, tuple[CoverageClaim, ...]] = {
    STATUTE_SOURCE_SLUG: _claims(
        STATUTE,
        "The current RCW from the root listing (101 titles), each title's listing and digest, "
        "and each chapter's digest: every section's cite and caption in legal order. Recorded "
        "by the #754 audit: the root, title 15's listing and digest, the 15.140 and 69.50 "
        "digests (69.50's 133 sections, .401 and .4011-.4018 apart). Current state from the "
        "first harvest; archive history is P5's (D3).",
        "LawPublishInfo/RcwPublishInfo.xml: the currency date (December 9, 2026 at the audit), "
        "with an ETag and a Last-Modified, so a daily conditional GET costs a 304. Every date "
        "observed from the first harvest is kept.",
    ),
    CODE_SOURCE_SLUG: _claims(
        CODE,
        "The current WAC from the root listing, each title's listing and digest, and each "
        "chapter's digest: every section's cite and caption in legal order, its "
        "formerly-codified block kept apart. Recorded by the #754 audit: title 314's listing "
        "(42 chapters) and the 314-55 digest. One WAC title and digest were read; another "
        "title's shape is counted if the parser can't read it.",
        "LawPublishInfo/WacPublishInfo.xml: the currency date and the WSR issue it is current "
        "through (November 18, 2026 and 26-24 at the audit), with an ETag and a Last-Modified. "
        "Every date observed from the first harvest is kept.",
    ),
}
