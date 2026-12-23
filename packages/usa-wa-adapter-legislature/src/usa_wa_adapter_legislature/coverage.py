"""WSL source coverage (#180) — what ``usa_wa_legislature`` serves, and how we know.

The single declaration behind every WSL-derived floor in the workspace. Before this,
``DEFAULT_HISTORY_FLOOR = "1991-92"`` lived in :mod:`sponsors.probe_identity`,
``DEFAULT_MEMBERSHIP_FLOOR = "1999-00"`` in ``membership.harvest``, and
``SWEEP_FLOOR_YEAR = 1991`` — the *same* fact as the first, in year form — was declared
independently in ``operators.invariants`` **and** in
``usa_wa_facts_seats.house_corroboration``. Each was a coverage audit's conclusion
recorded as a comment, so nothing could answer "which years rest on this archive, and when
was that last checked?"

**One source, several dimensions.** WSL serves ``GetSponsors`` back to 1991-92 but
``GetCommitteeMembers`` only to ~1999-00. A per-*source* floor cannot express that, which is
why :class:`~clearinghouse_core.source_coverage.CoverageClaim` keys on a ``dimension``.

The claims are pure Python, so importing this costs nothing and a CLI's ``--help`` still
works with no database; :func:`~clearinghouse_core.source_coverage.seed_source_coverage`
projects the same objects into ``clearinghouse_core.source_coverage`` from
:mod:`usa_wa_adapter_legislature.provisioning`. See that module for the seam's rationale.
"""

from __future__ import annotations

from datetime import date

from clearinghouse_core.source_coverage import CoverageClaim, CoverageStatus, claim_for

#: The WSL SOAP source slug — matches the ``Source`` row ``provisioning`` get-or-creates.
WSL_SOURCE_SLUG = "usa_wa_legislature"

#: ``SponsorService.GetSponsors(biennium)`` — the member roster archive (#77).
SPONSOR_ROSTER = "sponsor_roster"

#: ``CommitteeService.GetCommitteeMembers(biennium, agency, name)`` — the committee roster
#: archive (#82). A *different* floor from the sponsor roster, on the same source.
COMMITTEE_MEMBERSHIP = "committee_membership"

#: ``CommitteeActionService.GetCommitteeExecutiveActionsByBill`` signers' titles — the dated
#: committee-officer sightings (#649 archives them, #650 builds officer roles from them).
COMMITTEE_OFFICERS = "committee_officers"

#: LegislationService (#28), the #641 audit's dimensions (audited 2026-12-13): the by-year
#: version listing, the per-number record, the bulk introduced-since list, the status history,
#: the per-version sponsor list, and the committee a substitute names as its sponsor.
LEGISLATION_LIST = "legislation_list"
LEGISLATION_RECORD = "legislation_record"
LEGISLATION_BULK_SINCE = "legislation_bulk_since"
LEGISLATION_STATUS_HISTORY = "legislation_status_history"
BILL_SPONSORS = "bill_sponsors"
BILL_COMMITTEE_SPONSORS = "bill_committee_sponsors"

_LEGISLATION_AUDIT = date(2026, 12, 13)

#: AmendmentService and the amendment document list (#719), the #719 audit's dimensions
#: (audited 2026-12-18): ``GetAmendments(year)``, keyed by year, and
#: ``LegislativeDocumentService.GetAllDocumentsByClass(biennium, "Amendments")``, by biennium.
AMENDMENTS = "amendments"
AMENDMENT_DOCUMENTS = "amendment_documents"

_AMENDMENTS_AUDIT = date(2026, 12, 18)

#: ``LegislativeDocumentService.GetAllDocumentsByClass(biennium, "Bills")``, by biennium: every
#: bill text, session laws and resolutions included (#748's audit, 2026-12-22).
BILL_DOCUMENTS = "bill_documents"

_TEXT_AUDIT = date(2026, 12, 22)


def _legislation(
    dimension: str, start: str, end: str | None, status: CoverageStatus, notes: str
) -> CoverageClaim:
    return CoverageClaim(
        source_slug=WSL_SOURCE_SLUG,
        dimension=dimension,
        range_start=start,
        range_end=end,
        status=status,
        audited_at=_LEGISLATION_AUDIT,
        notes=notes,
    )


WSL_COVERAGE: tuple[CoverageClaim, ...] = (
    CoverageClaim(
        source_slug=WSL_SOURCE_SLUG,
        dimension=SPONSOR_ROSTER,
        range_start="1991-92",
        range_end=None,
        status=CoverageStatus.verified,
        audited_at=date(2026, 7, 8),
        notes=(
            "Probed live (#81): 1991-92 returns a roster, 1989-90 faults. Open-ended — the op "
            "serves the current biennium. The #77 harvest and the #78 span builders rest on "
            "this bound, as do the year-keyed succession sweeps via floor_year."
        ),
    ),
    CoverageClaim(
        source_slug=WSL_SOURCE_SLUG,
        dimension=COMMITTEE_MEMBERSHIP,
        range_start="1999-00",
        range_end=None,
        status=CoverageStatus.assumed,
        audited_at=date(2026, 7, 22),
        notes=(
            "ASSUMED, not verified: #82 recorded the floor as '~1999-00 — below it WSL's "
            "truncated old committee names don't resolve and the op faults', with no dated "
            "probe. The transport swallows that fault to an empty roster, so a wrong floor "
            "here fails silently (the sweep passes through clean) rather than loudly — which "
            "is exactly why it is worth re-auditing to promote to verified. audited_at is the "
            "date the claim was written down, not a probe date."
        ),
    ),
    CoverageClaim(
        source_slug=WSL_SOURCE_SLUG,
        dimension=COMMITTEE_OFFICERS,
        range_start="2003-04",
        range_end=None,
        status=CoverageStatus.verified,
        audited_at=date(2026, 12, 3),
        notes=(
            "Verified 2026-12-03 over #649's whole backfill (26,436 wires, 0 errors): every "
            "biennium from 2003-04 to 2025-26 stages officers in both chambers (2003-04: 83 "
            "House, 58 Senate officer-bienniums; #643's sample had found Senate titles only "
            "from 2005-06). 2001-02 answers 36 actions, all untitled. Observations only: an "
            "officer who signs no report is unseen, and a committee that reports no bills "
            "(Senate and House Rules) has none."
        ),
    ),
    # #641's CoverageClaim table (docs/research/2026-12-13-wsl-legislation-audit.md).
    _legislation(
        LEGISLATION_LIST,
        "1991-92",
        None,
        CoverageStatus.verified,
        "GetLegislationByYear answers from 1991; 1990 and 1989 fault. 2 calls per biennium. "
        "Lists only versions with status history: inactive versions are missing (2025-26: "
        "340), so it is not the complete version set.",
    ),
    _legislation(
        LEGISLATION_RECORD,
        "1991-92",
        None,
        CoverageStatus.verified,
        "GetLegislation(biennium, billNumber) returns every version of the number, both "
        "measures where an initiative and a House bill share one. 1989-90 faults.",
    ),
    _legislation(
        LEGISLATION_BULK_SINCE,
        "2023-24",
        None,
        CoverageStatus.verified,
        "GetLegislationIntroducedSince(date) has no upper bound and spans bienniums "
        "(2023-01-01: 10,046 rows). It lacks Senate resolutions and some appointments. Earlier "
        "since-dates were not tried.",
    ),
    _legislation(
        LEGISLATION_STATUS_HISTORY,
        "2001-02",
        None,
        CoverageStatus.verified,
        "The date-range and per-bill operations agree exactly. Complete per bill, not a "
        "window; WSL applies a date window loosely (rows dated outside it).",
    ),
    _legislation(
        LEGISLATION_STATUS_HISTORY,
        "1991-92",
        "1999-00",
        CoverageStatus.absent,
        "Empty, not a fault, for 1997-98 and 1999-00 (date range) and for 1991-92 and 1995-96 "
        "(per bill).",
    ),
    _legislation(
        BILL_SPONSORS,
        "1991-92",
        None,
        CoverageStatus.verified,
        "Per-version GetSponsors: 172 sampled calls, 0 unmatched ids. Faults on IL26-... "
        "initiative ids. Engrossed versions duplicate every row. Order starts at 0 or 1 by era.",
    ),
    _legislation(
        BILL_COMMITTEE_SPONSORS,
        "2025-26",
        None,
        CoverageStatus.verified,
        "40 of 40 sampled 2025-26 substitutes name the reporting committee. The start is a "
        "bound from the sample, not a measured edge.",
    ),
    _legislation(
        BILL_COMMITTEE_SPONSORS,
        "1991-92",
        "2023-24",
        CoverageStatus.assumed,
        "Served but incomplete: 9 of 24 sampled substitutes (1991-92 to 2021-22) name a "
        "committee, 15 are empty. 2023-24 was not sampled. CoverageStatus has no partial, so "
        "the rate lives here.",
    ),
    # #719's CoverageClaim table (docs/research/2026-12-18-wsl-amendments-audit.md).
    CoverageClaim(
        source_slug=WSL_SOURCE_SLUG,
        dimension=AMENDMENTS,
        range_start="2003",
        range_end=None,
        status=CoverageStatus.verified,
        audited_at=_AMENDMENTS_AUDIT,
        notes=(
            "GetAmendments(year): every year 2003 to 2026 answered (36,134 rows). One odd-year "
            "call covers the regular and special sessions."
        ),
    ),
    CoverageClaim(
        source_slug=WSL_SOURCE_SLUG,
        dimension=AMENDMENTS,
        range_start="2001",
        range_end="2002",
        status=CoverageStatus.absent,
        audited_at=_AMENDMENTS_AUDIT,
        notes="Empty, not a fault (#641). Earlier years were not asked.",
    ),
    CoverageClaim(
        source_slug=WSL_SOURCE_SLUG,
        dimension=AMENDMENT_DOCUMENTS,
        range_start="1991-92",
        range_end=None,
        status=CoverageStatus.verified,
        audited_at=_AMENDMENTS_AUDIT,
        notes=(
            "GetAllDocumentsByClass(biennium, Amendments): 1991-92, 2001-02 and 2025-26 "
            "answered; one document per amendment Name, with its chamber (Type), BillId, URLs "
            "and dates. Action and sponsor are free text. The bienniums between were not asked."
        ),
    ),
    CoverageClaim(
        source_slug=WSL_SOURCE_SLUG,
        dimension=BILL_DOCUMENTS,
        range_start="2021-22",
        range_end=None,
        status=CoverageStatus.verified,
        audited_at=_TEXT_AUDIT,
        notes=(
            "GetAllDocumentsByClass(biennium, Bills): 2021-22 (4,896 documents), 2025-26 (6,405) "
            "and 2027-28 (292, before its session) answered; one document per bill text, with "
            "its BillId, URLs and dates. 2023-24 was not asked."
        ),
    ),
    CoverageClaim(
        source_slug=WSL_SOURCE_SLUG,
        dimension=BILL_DOCUMENTS,
        range_start="1991-92",
        range_end="2019-20",
        status=CoverageStatus.assumed,
        audited_at=_TEXT_AUDIT,
        notes=(
            "The files exist (bills of 1991-92, 2003-04 and 2013-14 were read from the file "
            "server); the lists were not asked for."
        ),
    ),
)
"""Every coverage claim the WSL source makes. Seeded by ``provisioning.get_or_create_source``."""

#: The sponsor-roster claim — the floor for the #77 harvest, the #81 identity probe, and (via
#: :attr:`~clearinghouse_core.source_coverage.CoverageClaim.floor_year`) both odd-year
#: succession sweeps.
SPONSOR_ROSTER_COVERAGE = claim_for(WSL_COVERAGE, SPONSOR_ROSTER)

#: The committee-membership claim — the floor for the #82 harvest.
COMMITTEE_MEMBERSHIP_COVERAGE = claim_for(WSL_COVERAGE, COMMITTEE_MEMBERSHIP)

#: The committee-officer claim — the floor ``stg_wsl_committee_officers`` is tested against.
COMMITTEE_OFFICERS_COVERAGE = claim_for(WSL_COVERAGE, COMMITTEE_OFFICERS)

#: The legislation record's claim: the backfill's floor (#28).
LEGISLATION_RECORD_COVERAGE = claim_for(WSL_COVERAGE, LEGISLATION_RECORD)

#: The status history's served claim: the floor the backfill asks status windows from.
LEGISLATION_STATUS_COVERAGE = claim_for(WSL_COVERAGE, LEGISLATION_STATUS_HISTORY)

#: The amendment claim: the floor the nightly and the history count from (#719).
AMENDMENTS_COVERAGE = claim_for(WSL_COVERAGE, AMENDMENTS)
