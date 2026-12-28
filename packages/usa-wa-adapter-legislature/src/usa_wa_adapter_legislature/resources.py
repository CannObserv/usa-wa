"""The WSL archive's resource ids: prefixes, builders and parsers (#412).

Pure strings, shared by the raw-store harvest and the #302 pipeline's staging models.
They moved out of ``usa_wa_adapter_legislature.adapter`` because that module was the
Postgres write path, deleted in #412 PR F: the pipeline and the raw harvest must not import
it (the import-linter contract "The pipeline, the API and the raw harvests never import the
retired Postgres tier"). The committee-meetings key
lives beside its window arithmetic in :mod:`usa_wa_adapter_legislature.meetings.windows`.
"""

from __future__ import annotations

from datetime import date

COMMITTEES_RESOURCE_PREFIX = "committees:"
#: Historical full-roster archive (sub-project 3), distinct from the daily
#: ``committees:<biennium>`` GetActiveCommittees archive — a *different* SOAP
#: operation (``GetCommittees(biennium)`` full roster vs GetActiveCommittees'
#: implicit-current active set), so the wire genuinely differs and the two keys
#: never collide. The pipeline's committee staging reads only this key.
COMMITTEES_ROSTER_RESOURCE_PREFIX = "committees-roster:"
#: The member roster (P1b): ``sponsors:<biennium>`` drives ``SponsorService.GetSponsors``.
SPONSORS_RESOURCE_PREFIX = "sponsors:"
#: The committee roster key (#82): ``committee-members-hist:<biennium>:<id>:<agency>:<name>``
#: drives ``GetCommitteeMembers(biennium, agency, name)``. The biennium leads so a committee's
#: rosters sort by era; the id (which the members payload doesn't carry) lets the span builder
#: resolve the committee Org and key citations per (biennium, committee). The daily fan-out
#: keys this same op by the *current* biennium — it returns exactly the set the retired
#: ``GetActiveCommitteeMembers`` pull did — so one uniform archive covers current + history.
COMMITTEE_MEMBERS_HIST_RESOURCE_PREFIX = "committee-members-hist:"
#: One bill's committee executive actions (#649):
#: ``committee-exec-actions:<biennium>:<bill number>`` drives
#: ``CommitteeActionService.GetCommitteeExecutiveActionsByBill(biennium, billNumber)``. Keyed on
#: the request's own arguments, so epic #642's legislation build reads these wires by
#: (biennium, bill) rather than fetching them again.
COMMITTEE_EXEC_ACTIONS_RESOURCE_PREFIX = "committee-exec-actions:"
#: One committee's reported-out bill list over a date window (#649):
#: ``committee-reported:<biennium>:<begin>:<end>:<id>:<agency>:<name>`` drives
#: ``GetLegislationReportedOutOfCommittee(name, agency, begin, end)``. The backfill's window is
#: the whole biennium, the nightly's a few trailing days; both are the request, so the id says
#: which list a bill came from. The id leads, as in the members key, because the payload never
#: carries the committee.
COMMITTEE_REPORTED_RESOURCE_PREFIX = "committee-reported:"


# --- LegislationService (#28) -------------------------------------------------------------
#
# Each id is its request's own arguments, as #649's are, so a resumed backfill knows what the
# store holds and staging reads a wire's scope off its id. None begins with ``sponsors``: that
# prefix is the member roster's, and staging selects by ``startswith``.

#: ``legislation-types:<biennium>`` drives ``GetLegislationTypes()`` (no arguments): the
#: vocabulary as the harvest of ``<biennium>`` read it.
LEGISLATION_TYPES_RESOURCE_PREFIX = "legislation-types:"
#: ``legislation-list:<year>`` drives ``GetLegislationByYear(year)``.
LEGISLATION_LIST_RESOURCE_PREFIX = "legislation-list:"
#: ``legislation:<biennium>:<bill number>`` drives ``GetLegislation(biennium, billNumber)``.
LEGISLATION_RESOURCE_PREFIX = "legislation:"
#: ``legislation-since:<date>`` drives ``GetLegislationIntroducedSince(sinceDate)``.
LEGISLATION_SINCE_RESOURCE_PREFIX = "legislation-since:"
#: ``legislation-prefiled:<biennium>`` drives ``GetPrefiledLegislation()`` (no arguments): the
#: prefile list of the filing biennium ``<biennium>``.
LEGISLATION_PREFILED_RESOURCE_PREFIX = "legislation-prefiled:"
#: ``legislation-status:<biennium>:<begin>:<end>`` drives
#: ``GetLegislativeStatusChangesByDateRange(biennium, beginDate, endDate)``.
LEGISLATION_STATUS_RESOURCE_PREFIX = "legislation-status:"
#: ``bill-sponsors:<biennium>:<bill id>`` drives ``LegislationService.GetSponsors(biennium,
#: billId)`` the first time a version is seen; ``bill-sponsors-settled:`` the same call once
#: the cosponsor window has closed (or a closed biennium's only ask). Two ids, not one id
#: fetched twice: staging reads the newest wire per id, and a settled list identical to the
#: first would otherwise be indistinguishable from it (#28 C4).
BILL_SPONSORS_RESOURCE_PREFIX = "bill-sponsors:"
BILL_SPONSORS_SETTLED_RESOURCE_PREFIX = "bill-sponsors-settled:"


def legislation_types_resource_id(biennium: str) -> str:
    """Build ``legislation-types:<biennium>``."""
    return f"{LEGISLATION_TYPES_RESOURCE_PREFIX}{biennium}"


def legislation_list_resource_id(year: int) -> str:
    """Build ``legislation-list:<year>``."""
    return f"{LEGISLATION_LIST_RESOURCE_PREFIX}{year}"


def parse_legislation_list_resource_id(resource_id: str) -> int:
    """Parse ``legislation-list:<year>`` → year."""
    return int(_without_prefix(resource_id, LEGISLATION_LIST_RESOURCE_PREFIX))


def legislation_resource_id(biennium: str, bill_number: int) -> str:
    """Build ``legislation:<biennium>:<bill number>``."""
    return f"{LEGISLATION_RESOURCE_PREFIX}{biennium}:{bill_number}"


def parse_legislation_resource_id(resource_id: str) -> tuple[str, int]:
    """Parse ``legislation:<biennium>:<bill number>`` → (biennium, bill number)."""
    biennium, bill_number = _without_prefix(resource_id, LEGISLATION_RESOURCE_PREFIX).split(":")
    return biennium, int(bill_number)


def legislation_since_resource_id(since: date) -> str:
    """Build ``legislation-since:<date>``."""
    return f"{LEGISLATION_SINCE_RESOURCE_PREFIX}{since.isoformat()}"


def parse_legislation_since_resource_id(resource_id: str) -> date:
    """Parse ``legislation-since:<date>`` → the since-date."""
    return date.fromisoformat(_without_prefix(resource_id, LEGISLATION_SINCE_RESOURCE_PREFIX))


def legislation_prefiled_resource_id(biennium: str) -> str:
    """Build ``legislation-prefiled:<biennium>``."""
    return f"{LEGISLATION_PREFILED_RESOURCE_PREFIX}{biennium}"


def legislation_status_resource_id(biennium: str, begin: date, end: date) -> str:
    """Build ``legislation-status:<biennium>:<begin>:<end>``."""
    return f"{LEGISLATION_STATUS_RESOURCE_PREFIX}{biennium}:{begin.isoformat()}:{end.isoformat()}"


def parse_legislation_status_resource_id(resource_id: str) -> tuple[str, date, date]:
    """Parse ``legislation-status:<biennium>:<begin>:<end>`` → (biennium, begin, end)."""
    rest = _without_prefix(resource_id, LEGISLATION_STATUS_RESOURCE_PREFIX)
    biennium, begin, end = rest.split(":")
    return biennium, date.fromisoformat(begin), date.fromisoformat(end)


def bill_sponsors_resource_id(biennium: str, bill_id: str) -> str:
    """Build ``bill-sponsors:<biennium>:<bill id>`` (the first-seen ask)."""
    return f"{BILL_SPONSORS_RESOURCE_PREFIX}{biennium}:{bill_id}"


def bill_sponsors_settled_resource_id(biennium: str, bill_id: str) -> str:
    """Build ``bill-sponsors-settled:<biennium>:<bill id>`` (the settled ask)."""
    return f"{BILL_SPONSORS_SETTLED_RESOURCE_PREFIX}{biennium}:{bill_id}"


def parse_bill_sponsors_resource_id(resource_id: str) -> tuple[str, str]:
    """Parse either sponsor-ask id → (biennium, bill id). The bill id is WSL's opaque version
    id (``2SSB 5186``), returned whole: nothing here reads its prefix."""
    for prefix in (BILL_SPONSORS_SETTLED_RESOURCE_PREFIX, BILL_SPONSORS_RESOURCE_PREFIX):
        if resource_id.startswith(prefix):
            biennium, bill_id = resource_id[len(prefix) :].split(":", 1)
            return biennium, bill_id
    raise ValueError(f"not a bill-sponsors resource id: {resource_id!r}")


def committee_members_hist_resource_id(
    biennium: str, committee_source_id: str, agency: str, committee_name: str
) -> str:
    """Build the ``committee-members-hist:<biennium>:<id>:<agency>:<name>`` resource id (#82)."""
    return (
        f"{COMMITTEE_MEMBERS_HIST_RESOURCE_PREFIX}{biennium}:{committee_source_id}:"
        f"{agency}:{committee_name}"
    )


def parse_committee_members_hist_resource_id(resource_id: str) -> tuple[str, str, str, str]:
    """Parse ``committee-members-hist:<biennium>:<id>:<agency>:<name>`` →
    (biennium, committee_id, agency, name).

    Splits on the first three colons only, so a committee ``Name`` containing a colon
    (none do today) still round-trips in the trailing segment."""
    rest = resource_id[len(COMMITTEE_MEMBERS_HIST_RESOURCE_PREFIX) :]
    biennium, committee_source_id, agency, committee_name = rest.split(":", 3)
    return biennium, committee_source_id, agency, committee_name


def committee_exec_actions_resource_id(biennium: str, bill_number: int) -> str:
    """Build the ``committee-exec-actions:<biennium>:<bill number>`` resource id (#649)."""
    return f"{COMMITTEE_EXEC_ACTIONS_RESOURCE_PREFIX}{biennium}:{bill_number}"


def parse_committee_exec_actions_resource_id(resource_id: str) -> tuple[str, int]:
    """Parse ``committee-exec-actions:<biennium>:<bill number>`` → (biennium, bill number)."""
    rest = _without_prefix(resource_id, COMMITTEE_EXEC_ACTIONS_RESOURCE_PREFIX)
    biennium, bill_number = rest.split(":")
    return biennium, int(bill_number)


def committee_reported_resource_id(
    biennium: str,
    begin: date,
    end: date,
    committee_source_id: str,
    agency: str,
    committee_name: str,
) -> str:
    """Build ``committee-reported:<biennium>:<begin>:<end>:<id>:<agency>:<name>`` (#649)."""
    return (
        f"{COMMITTEE_REPORTED_RESOURCE_PREFIX}{biennium}:{begin.isoformat()}:{end.isoformat()}:"
        f"{committee_source_id}:{agency}:{committee_name}"
    )


def parse_committee_reported_resource_id(
    resource_id: str,
) -> tuple[str, date, date, str, str, str]:
    """Parse a ``committee-reported:`` id → (biennium, begin, end, committee id, agency, name).

    Splits on the first five colons only, so a committee name with a colon round-trips."""
    rest = _without_prefix(resource_id, COMMITTEE_REPORTED_RESOURCE_PREFIX)
    biennium, begin, end, committee_source_id, agency, committee_name = rest.split(":", 5)
    return (
        biennium,
        date.fromisoformat(begin),
        date.fromisoformat(end),
        committee_source_id,
        agency,
        committee_name,
    )


# --- AmendmentService and LegislativeDocumentService (#719) ------------------------------
#
# Neither begins another prefix nor is begun by one (staging selects by ``startswith``).

#: ``amendments:<year>`` drives ``AmendmentService.GetAmendments(year)``.
AMENDMENTS_RESOURCE_PREFIX = "amendments:"
#: ``amendment-documents:<biennium>`` drives
#: ``LegislativeDocumentService.GetAllDocumentsByClass(biennium, "Amendments")``.
AMENDMENT_DOCUMENTS_RESOURCE_PREFIX = "amendment-documents:"
#: ``bill-documents:<biennium>`` drives
#: ``LegislativeDocumentService.GetAllDocumentsByClass(biennium, "Bills")`` (#748).
BILL_DOCUMENTS_RESOURCE_PREFIX = "bill-documents:"


def amendments_resource_id(year: int) -> str:
    """Build ``amendments:<year>``."""
    return f"{AMENDMENTS_RESOURCE_PREFIX}{year}"


def parse_amendments_resource_id(resource_id: str) -> int:
    """Parse ``amendments:<year>`` → year."""
    return int(_without_prefix(resource_id, AMENDMENTS_RESOURCE_PREFIX))


def amendment_documents_resource_id(biennium: str) -> str:
    """Build ``amendment-documents:<biennium>``."""
    return f"{AMENDMENT_DOCUMENTS_RESOURCE_PREFIX}{biennium}"


def parse_amendment_documents_resource_id(resource_id: str) -> str:
    """Parse ``amendment-documents:<biennium>`` → biennium."""
    return _without_prefix(resource_id, AMENDMENT_DOCUMENTS_RESOURCE_PREFIX)


def bill_documents_resource_id(biennium: str) -> str:
    """Build ``bill-documents:<biennium>``."""
    return f"{BILL_DOCUMENTS_RESOURCE_PREFIX}{biennium}"


def parse_bill_documents_resource_id(resource_id: str) -> str:
    """Parse ``bill-documents:<biennium>`` → biennium."""
    return _without_prefix(resource_id, BILL_DOCUMENTS_RESOURCE_PREFIX)


# --- CommitteeMeetingService's agendas (#67) ---------------------------------------------

#: ``committee-meeting-items:<agenda id>`` drives ``GetCommitteeMeetingItems(agendaId)``. An
#: ``AgendaId`` is unique over every biennium held (26,178, 2026-12-28), so it is the whole key.
#: An agenda changes until a day after its meeting: each distinct answer is one manifest entry.
MEETING_ITEMS_RESOURCE_PREFIX = "committee-meeting-items:"
#: ``committee-meetings-upcoming:<biennium>`` drives ``GetCommitteeMeetings`` over the few days
#: either side of now, which the entry's ``url`` names. Not ``committee-meetings:``: staging
#: reads a meeting its window's newest wire does not list as withdrawn.
UPCOMING_MEETINGS_RESOURCE_PREFIX = "committee-meetings-upcoming:"


def meeting_items_resource_id(agenda_id: int) -> str:
    """Build ``committee-meeting-items:<agenda id>``."""
    return f"{MEETING_ITEMS_RESOURCE_PREFIX}{agenda_id}"


def parse_meeting_items_resource_id(resource_id: str) -> int:
    """Parse ``committee-meeting-items:<agenda id>`` → agenda id."""
    return int(_without_prefix(resource_id, MEETING_ITEMS_RESOURCE_PREFIX))


def upcoming_meetings_resource_id(biennium: str) -> str:
    """Build ``committee-meetings-upcoming:<biennium>``."""
    return f"{UPCOMING_MEETINGS_RESOURCE_PREFIX}{biennium}"


def _without_prefix(resource_id: str, prefix: str) -> str:
    if not resource_id.startswith(prefix):
        raise ValueError(f"not a {prefix!r} resource id: {resource_id!r}")
    return resource_id[len(prefix) :]
