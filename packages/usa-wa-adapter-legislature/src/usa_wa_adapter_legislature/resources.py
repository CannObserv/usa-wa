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


def _without_prefix(resource_id: str, prefix: str) -> str:
    if not resource_id.startswith(prefix):
        raise ValueError(f"not a {prefix!r} resource id: {resource_id!r}")
    return resource_id[len(prefix) :]
