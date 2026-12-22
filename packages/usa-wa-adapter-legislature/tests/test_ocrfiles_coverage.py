"""The two OCR sources and their declared coverage (#761, spec § Harvest and refresh)."""

from __future__ import annotations

from datetime import date

from clearinghouse_core.source_coverage import CoverageStatus
from usa_wa_adapter_legislature.ocrfiles.coverage import (
    CODE,
    CODE_SOURCE_SLUG,
    CURRENCY,
    INDEX,
    OCR_CODE_BY_CITE,
    OCR_CODES,
    OCRFILES_COVERAGE,
    STATUTE,
    STATUTE_SOURCE_SLUG,
)


def test_one_slug_per_code():
    assert STATUTE_SOURCE_SLUG == "usa_wa_ocr_statute"
    assert CODE_SOURCE_SLUG == "usa_wa_ocr_code"
    assert (STATUTE.slug, CODE.slug) == (STATUTE_SOURCE_SLUG, CODE_SOURCE_SLUG)
    assert OCR_CODES == (STATUTE, CODE)


def test_each_code_carries_its_citation_prefix_and_label():
    """The datasets say statute/code; the keys and the server say rcw/wac (spec § Entities)."""
    assert (STATUTE.key, STATUTE.cite, STATUTE.label) == ("statute", "rcw", "RCW")
    assert (CODE.key, CODE.cite, CODE.label) == ("code", "wac", "WAC")
    assert OCR_CODE_BY_CITE == {"rcw": STATUTE, "wac": CODE}


def test_the_entry_urls():
    assert STATUTE.publish_url.endswith("/Law/LawPublishInfo/RcwPublishInfo.xml")
    assert CODE.root_url == "https://lawfilesext.leg.wa.gov/Law/WAC/"


def test_each_slug_declares_index_and_currency_verified_at_the_audit():
    assert set(OCRFILES_COVERAGE) == {STATUTE_SOURCE_SLUG, CODE_SOURCE_SLUG}
    for slug, claims in OCRFILES_COVERAGE.items():
        assert sorted(c.dimension for c in claims) == [CURRENCY, INDEX]
        for claim in claims:
            assert claim.source_slug == slug
            assert claim.status is CoverageStatus.verified
            assert claim.audited_at == date(2026, 12, 21)
            assert claim.range_start == "2026"
            assert claim.range_end is None  # current state, accumulating forward
            assert claim.notes.strip()
