"""The caucus sources' declarations (#647)."""

from __future__ import annotations

from usa_wa_adapter_legislature.caucus.coverage import (
    CAUCUS_BY_CODE,
    CAUCUS_COVERAGE,
    CAUCUSES,
    PROPOSED_COMMITTEE_OFFICERS,
    ROUTE_INTERNET_ARCHIVE,
)
from usa_wa_adapter_legislature.caucus.resources import CURRENT_CYCLE


def test_one_slug_per_caucus() -> None:
    slugs = [c.slug for c in CAUCUSES]
    assert slugs == [
        "usa_wa_caucus_sdc",
        "usa_wa_caucus_src",
        "usa_wa_caucus_hdc",
        "usa_wa_caucus_hrc",
    ]
    assert set(CAUCUS_COVERAGE) == set(slugs)
    assert set(CAUCUS_BY_CODE) == {"sdc", "src", "hdc", "hrc"}


def test_the_blocked_sites_are_reached_only_through_the_archive() -> None:
    """SRC (Cloudflare challenge) and HRC (403) are never requested directly (#643)."""
    blocked = {c.code for c in CAUCUSES if c.route == ROUTE_INTERNET_ARCHIVE}
    assert blocked == {"src", "hrc"}


def test_every_claim_covers_the_current_cycle() -> None:
    for slug, claims in CAUCUS_COVERAGE.items():
        [claim] = claims
        assert claim.source_slug == slug
        assert claim.dimension == PROPOSED_COMMITTEE_OFFICERS
        assert (claim.range_start, claim.range_end) == (CURRENT_CYCLE.biennium,) * 2


def test_hosts() -> None:
    assert [c.host for c in CAUCUSES] == [
        "senatedemocrats.wa.gov",
        "src.wastateleg.org",
        "housedemocrats.wa.gov",
        "houserepublicans.wa.gov",
    ]
