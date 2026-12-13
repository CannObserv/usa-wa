"""The four caucus sources and their declared coverage (#647, the #180 pattern).

**One slug per caucus.** Each caucus is its own publisher, reached its own way, and covers
different years:

- **SDC:** a PDF in its WordPress media library.
- **HDC:** per-member press releases since 2019.
- **SRC and HRC:** PDFs whose sites refuse automated clients, so they come only through the
  Internet Archive or an operator's hand.

A single slug with the caucus in the resource id would blur all three differences into one
coverage row (ARCHITECTURE.md: one slug per feed).

**The claims are forward capture.** Past proposals survive for only two to seven bienniums
per caucus (#643 § Sources at a glance), so the proposed stage is claimed from 2027-28, the
first cycle archived as it was published. The ceiling is closed at 2027-28 because the
capture runs one dated cycle at a time. Rolling to 2029-30 re-audits these claims.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from clearinghouse_core.source_coverage import CoverageClaim, CoverageStatus

SDC_SOURCE_SLUG = "usa_wa_caucus_sdc"
SRC_SOURCE_SLUG = "usa_wa_caucus_src"
HDC_SOURCE_SLUG = "usa_wa_caucus_hdc"
HRC_SOURCE_SLUG = "usa_wa_caucus_hrc"

#: The committee officers (chair, vice chair, ranking member and their variants) a caucus
#: proposes before the session: the proposed (``-elect``) stage of role shape C (#640).
PROPOSED_COMMITTEE_OFFICERS = "proposed_committee_officers"

#: How a caucus's documents are discovered and fetched. Each names a reader in
#: :mod:`~usa_wa_adapter_legislature.caucus.discovery`.
ROUTE_WP_MEDIA = "wp-media"
ROUTE_WP_FEED = "wp-feed"
ROUTE_INTERNET_ARCHIVE = "internet-archive"


@dataclass(frozen=True)
class Caucus:
    """One caucus as a source: its slug, its site, the route its documents take, and the
    chamber whose committees its proposal names (#676)."""

    code: str
    slug: str
    name: str
    site: str
    route: str
    chamber: str

    @property
    def host(self) -> str:
        """The site's host, ``www.``-less."""
        return self.site.split("://", 1)[1].split("/", 1)[0].removeprefix("www.")


SDC = Caucus(
    "sdc",
    SDC_SOURCE_SLUG,
    "Senate Democratic Caucus",
    "https://senatedemocrats.wa.gov",
    ROUTE_WP_MEDIA,
    "Senate",
)
SRC = Caucus(
    "src",
    SRC_SOURCE_SLUG,
    "Senate Republican Caucus",
    "https://src.wastateleg.org",
    ROUTE_INTERNET_ARCHIVE,
    "Senate",
)
HDC = Caucus(
    "hdc",
    HDC_SOURCE_SLUG,
    "House Democratic Caucus",
    "https://housedemocrats.wa.gov",
    ROUTE_WP_FEED,
    "House",
)
HRC = Caucus(
    "hrc",
    HRC_SOURCE_SLUG,
    "House Republican Caucus",
    "https://houserepublicans.wa.gov",
    ROUTE_INTERNET_ARCHIVE,
    "House",
)

#: Every caucus, in the order a run visits them.
CAUCUSES: tuple[Caucus, ...] = (SDC, SRC, HDC, HRC)
CAUCUS_BY_CODE: dict[str, Caucus] = {c.code: c for c in CAUCUSES}

_AUDITED = date(2026, 12, 1)


def _claim(
    slug: str, status: CoverageStatus, notes: str, audited: date = _AUDITED
) -> CoverageClaim:
    return CoverageClaim(
        source_slug=slug,
        dimension=PROPOSED_COMMITTEE_OFFICERS,
        range_start="2027-28",
        range_end="2027-28",
        status=status,
        audited_at=audited,
        notes=notes,
    )


CAUCUS_COVERAGE: dict[str, tuple[CoverageClaim, ...]] = {
    SDC_SOURCE_SLUG: (
        _claim(
            SDC_SOURCE_SLUG,
            CoverageStatus.verified,
            "The 2027 proposal is live on-site and listed in the WordPress media library "
            "(StandingCommitteeMembership2027.pdf, uploaded 2026-11-24, sha256 39866ab3…, equal "
            "to the #643 cassette). Re-checked daily to 2027-01-11 for revisions (#647). "
            "Earlier cycles survive for 2015, 2017, 2021-25 only (#643).",
        ),
    ),
    SRC_SOURCE_SLUG: (
        _claim(
            SRC_SOURCE_SLUG,
            CoverageStatus.assumed,
            "Waiting: the site answers automated clients with a Cloudflare challenge, so the "
            "proposal comes through the Internet Archive or an operator-supplied file. As of "
            "2026-12-01 the Archive holds no 2026-11/12 upload (newest capture 2026-11-17). "
            "Earlier: 2019 and 2025-26 only, both via the Archive (#643).",
        ),
    ),
    HDC_SOURCE_SLUG: (
        _claim(
            HDC_SOURCE_SLUG,
            CoverageStatus.assumed,
            "Per-member press releases ('elected … chair'), enumerated from the site's RSS "
            "feed (the REST API answers 403), plus a slate a caucus sends only by email, "
            "handed over by the operator and checked by its ARC chain (#704). As of "
            "2026-12-08: three 2027-28 chair posts (Cortes, Jurado Stonier, Ortiz-Self, all "
            "2026-12-07), and the full slate of 18 committees, sent by email on 2026-12-07 "
            "('House Democrats name committee leadership for 2027-28'). The slate names "
            "projected officers, to be confirmed by the chamber on day one, not adopted "
            "roles. The 2025 cycle had three posts (2024-12-12, 2025-01-10, 2025-01-13).",
            date(2026, 12, 8),
        ),
    ),
    HRC_SOURCE_SLUG: (
        _claim(
            HRC_SOURCE_SLUG,
            CoverageStatus.assumed,
            "Waiting: the site answers 403 to automated clients, robots.txt included, so the "
            "proposal comes through the Internet Archive or an operator-supplied file. As of "
            "2026-12-01 the Archive holds no 2026-11/12 upload (newest capture 2026-11-18). "
            "Earlier: 2019 and 2021-22 only (#643).",
        ),
    ),
}
