"""The caucus sources' declarations (#647)."""

from __future__ import annotations

from datetime import date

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


def test_hdc_names_its_slate_a_proposal_audited_on_its_own_date() -> None:
    """#704: the 2027-28 slate came by email on 2026-12-07. It names projected officers, to
    be confirmed by the chamber on day one, never adopted roles. Only HDC was re-audited."""
    [hdc] = CAUCUS_COVERAGE["usa_wa_caucus_hdc"]
    assert hdc.audited_at == date(2026, 12, 8)
    assert "email" in hdc.notes
    assert "projected" in hdc.notes
    assert "no 2027-28 chair announcement" not in hdc.notes
    others = [c for slug, (c,) in CAUCUS_COVERAGE.items() if slug != "usa_wa_caucus_hdc"]
    assert {c.audited_at for c in others} == {date(2026, 12, 1)}


def test_each_caucus_names_its_chamber():
    """#676: a proposal names a chamber's committees, and the caucus says which chamber."""
    assert {c.code: c.chamber for c in CAUCUSES} == {
        "sdc": "Senate",
        "src": "Senate",
        "hdc": "House",
        "hrc": "House",
    }
