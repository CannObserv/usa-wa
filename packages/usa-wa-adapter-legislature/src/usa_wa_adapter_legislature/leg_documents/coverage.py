"""The directory and journal sources, and their declared coverage (#648, the #180 pattern).

**One slug per feed** (ARCHITECTURE.md). The directories and the journals are different
documents, found on different pages, attesting different stages (#643): a directory is the
*published* list, one snapshot per edition; a day-one journal records the *adoption* itself.

**The claims are #643's table, as edition presence.** #643 fetched every edition and searched
each for the officer keywords; it parsed no rows. So every directory officer claim is ``assumed``
and says so, until #650's parse turns presence into counts and promotes it. Edition presence
itself was measured edition by edition, so ``directory_edition`` is ``verified``, with the years
that have no edition as ``absent`` claims. The 2025 day-one Journals are parsed (#675), so that
biennium's claim is ``verified`` with its counts; a later Journal is read by the same parser and
stays ``assumed`` until its own parse is measured.

**The ceiling is the audited edition, 2025-26** (CR 12). The monthly re-check archives a later
edition on its own and exits 0, but archiving is not auditing: a claim's range is raised by a
re-audit (#650's parse of the new edition), never by the harvest.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from clearinghouse_core.source_coverage import CoverageClaim, CoverageStatus
from usa_wa_adapter_legislature.leg_documents.resources import (
    DIRECTORY_RESOURCE_PREFIX,
    JOURNAL_RESOURCE_PREFIX,
)

DIRECTORY_SOURCE_SLUG = "usa_wa_legislature_directory"
JOURNAL_SOURCE_SLUG = "usa_wa_legislature_journal"

#: An edition of the directory exists for the year.
DIRECTORY_EDITION = "directory_edition"
#: Each standing committee's chair, vice chair and ranking minority member, as a directory
#: edition prints them.
COMMITTEE_CHAIR = "committee_chair"
COMMITTEE_VICE_CHAIR = "committee_vice_chair"
COMMITTEE_RANKING_MEMBER = "committee_ranking_member"
#: The committee officers as adopted on the session's first day (Senate vote, House
#: announcement), as the day-one journal prints them.
DAY_ONE_COMMITTEE_OFFICERS = "day_one_committee_officers"

_LEG = "https://leg.wa.gov"
_DAILY_JOURNALS = f"{_LEG}/bills-meetings-and-session/session/session-documents/daily-journals"

#: The first year whose day-one journals are archived. A biennium opens in an odd year, and
#: the monthly re-check reaches each later one (2027, 2029, …) with no code change.
JOURNAL_FLOOR_YEAR = 2025


@dataclass(frozen=True)
class Feed:
    """One feed as a source: its slug, its resource prefix and the pages that list it."""

    code: str
    slug: str
    name: str
    resource_prefix: str
    index_urls: tuple[str, ...]


DIRECTORY = Feed(
    "directory",
    DIRECTORY_SOURCE_SLUG,
    "Telephone Directory & Committee Assignments",
    DIRECTORY_RESOURCE_PREFIX,
    (f"{_LEG}/legislators/legislator-directories/",),
)
JOURNAL = Feed(
    "journal",
    JOURNAL_SOURCE_SLUG,
    "Daily Journals, day one",
    JOURNAL_RESOURCE_PREFIX,
    (
        f"{_DAILY_JOURNALS}/house-daily-journals/",
        f"{_DAILY_JOURNALS}/senate-daily-journals/",
    ),
)

#: Every feed, in the order a run visits them.
FEEDS: tuple[Feed, ...] = (DIRECTORY, JOURNAL)
FEED_BY_CODE: dict[str, Feed] = {f.code: f for f in FEEDS}

_AUDITED = date(2026, 12, 1)
_LATEST = "2025-26"
_PRESENCE = (
    "Edition presence, not parsed rows: #643 searched each of the 70 editions for the "
    "officer keywords. #650's parse turns this into counts, and only then is it verified."
)

#: The day #678 parsed the 1992 → 2025-26 editions.
_DIRECTORIES_PARSED = date(2026, 12, 4)
_PARSED = (
    "Parsed by #678 (directory_officers): 32 editions, 1992 to 2025-26, each standing "
    "committee block read to its printed size, 4,239 rows staged, 97 refused and named "
    "(a block whose names miss its size, an OCR-garbled name, a line in no block)."
)

#: The years #643 found no directory edition for.
MISSING_EDITIONS = ("1931", "1945", "1953", "1991", "1994", "2024")


def _directory(
    dimension: str,
    start: str,
    end: str | None,
    status: CoverageStatus,
    notes: str,
    audited: date = _AUDITED,
) -> CoverageClaim:
    return CoverageClaim(
        source_slug=DIRECTORY_SOURCE_SLUG,
        dimension=dimension,
        range_start=start,
        range_end=end,
        status=status,
        audited_at=audited,
        notes=notes,
    )


DIRECTORY_COVERAGE: tuple[CoverageClaim, ...] = (
    _directory(
        DIRECTORY_EDITION,
        "1929",
        _LATEST,
        CoverageStatus.verified,
        "70 editions on leg.wa.gov/legislators/legislator-directories/, each fetched and "
        "digested by #643 and archived by #648. One edition per biennium to 1975, then "
        "per year; mid-biennium editions (1977-79 (1978), 2005 rev, 1975 Ex S) included.",
    ),
    *(
        _directory(
            DIRECTORY_EDITION,
            year,
            year,
            CoverageStatus.absent,
            "No edition on the index page (#643).",
        )
        for year in MISSING_EDITIONS
    ),
    _directory(
        COMMITTEE_CHAIR,
        "1929",
        "1990",
        CoverageStatus.assumed,
        f"{_PRESENCE} No committee section in 1967-69 or the 1975 regular edition; the "
        "1979-80 House section not found [unverified]. Gaps where no edition exists are "
        "the directory_edition absent claims. #681 parses these editions.",
    ),
    _directory(
        COMMITTEE_CHAIR,
        "1992",
        _LATEST,
        CoverageStatus.verified,
        f"{_PARSED} 1,158 chairs. The Senate Rules chair is the Lt. Governor, no member "
        "(refused presiding_officer).",
        _DIRECTORIES_PARSED,
    ),
    _directory(
        COMMITTEE_VICE_CHAIR,
        "1935",
        "1990",
        CoverageStatus.assumed,
        f"{_PRESENCE} 'Vice Chairman' from 1935; 'Vice Chairwoman' in 1977. #681 parses "
        "these editions.",
    ),
    _directory(
        COMMITTEE_VICE_CHAIR,
        "1992",
        _LATEST,
        CoverageStatus.verified,
        f"{_PARSED} 1,316 vice chairs.",
        _DIRECTORIES_PARSED,
    ),
    _directory(
        COMMITTEE_RANKING_MEMBER,
        "1977",
        "1978",
        CoverageStatus.assumed,
        f"{_PRESENCE} 'Ranking Minority Member' inline in the 1977 and 1978 editions.",
    ),
    _directory(
        COMMITTEE_RANKING_MEMBER,
        "1979",
        "1980",
        CoverageStatus.absent,
        "Neither 1979-80 edition marks a ranking member (#643).",
    ),
    _directory(
        COMMITTEE_RANKING_MEMBER,
        "1981",
        "1990",
        CoverageStatus.assumed,
        f"{_PRESENCE} By star legend from 1981, per edition and per chamber; the OCR'd "
        "legends before ~2005 can't be read reliably, so the mapping is curated per edition. "
        "#681 parses these editions.",
    ),
    _directory(
        COMMITTEE_RANKING_MEMBER,
        "1992",
        _LATEST,
        CoverageStatus.verified,
        f"{_PARSED} 1,039 ranking members and 629 assistants, by the star legend curated "
        "per edition and chamber (LEGENDS) and the OCR's readings of the stars (OCR_STARS); "
        "the 1999-2001 House, tied, stars no one.",
        _DIRECTORIES_PARSED,
    ),
)

#: The day #675 parsed and reconciled the 2025 day-one Journals.
_JOURNALS_PARSED = date(2026, 12, 3)

JOURNAL_COVERAGE: tuple[CoverageClaim, ...] = (
    CoverageClaim(
        source_slug=JOURNAL_SOURCE_SLUG,
        dimension=DAY_ONE_COMMITTEE_OFFICERS,
        range_start="2025-26",
        range_end="2025-26",
        status=CoverageStatus.verified,
        audited_at=_JOURNALS_PARSED,
        notes=(
            "Parsed by #675 (journal_officers): 138 adopted officers, House 87 in 19 "
            "committees and Senate 51 in 15, every block read to its printed size. Against "
            "CommitteeActionService: 133 sign reports under the adopted title, 4 never do "
            "(House and Senate Rules, which report no bills, and a vice chair who left the "
            "House eight days in), 1 is the Lt. Governor, who chairs Senate Rules and is no "
            "member. Every archived issue of a Journal (hj_25_001 two, sj_25_001 three) "
            "prints the same list. 2005-2023 daily journals exist on-site and are not archived."
        ),
    ),
    CoverageClaim(
        source_slug=JOURNAL_SOURCE_SLUG,
        dimension=DAY_ONE_COMMITTEE_OFFICERS,
        range_start="2027-28",
        range_end=None,
        status=CoverageStatus.assumed,
        audited_at=_JOURNALS_PARSED,
        notes=(
            "Each later biennium's day one is reached by the monthly re-check and read by "
            "the 2025 parser with no code change (#675); its refusals are named nightly. "
            "Assumed until that Journal's parse is measured against its printed sizes and "
            "CommitteeActionService, as 2025's was."
        ),
    ),
)

LEG_DOCUMENTS_COVERAGE: dict[str, tuple[CoverageClaim, ...]] = {
    DIRECTORY_SOURCE_SLUG: DIRECTORY_COVERAGE,
    JOURNAL_SOURCE_SLUG: JOURNAL_COVERAGE,
}
