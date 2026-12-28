"""Projected committee officers (#676): each caucus's proposal → Chair-elect, Vice Chair-elect.

``stg_caucus_committee_officers`` holds what each caucus Committee-on-Committees revision
prints. This builds the **projected** stage of role shape C (#650, owner 2026-12-01): every
officer a caucus names before day one is a projected role, rendered *Chair-elect*, *Vice
Chair-elect* whatever verb the source uses, until the chamber votes on day one (owner,
2026-12-08). One span per (member, projected title, committee), on the
``committee-*-elect`` kinds, beside (never instead of) the officer roles the chamber adopts.

**When.** The caucus's vote is the start. Where a source dates it (#727), the span opens on
that day, ``dated`` to the day and cited to the source: a curated entry
(:data:`CAUCUS_DECISIONS`), never a date parsed off the source's prose. Elsewhere — no slate
prints its date, and SDC's proposal prints none — a ``dated`` window, as #600's member-elect,
from general election day — no caucus names the chamber's officers before the chamber is
elected, and a printing earlier still opens on its own day — to the first revision printing
the role (``valid_from_latest``, the field a consumer that stores one date takes). A role a
later revision adds opens no earlier than the day after the last revision printing its
committee without it. A decision dates the slate the caucus first printed, so it dates only
a role that slate names, whose window holds the day: a role first read in a later revision
(added, on a committee first printed or first read later) or printed before the decision
keeps its window.
The stage closes at adoption whatever happens to it: a role still standing ends on the eve of
day one (``dated``; RCW 44.04.021 opens the term), never open and never ``is_active`` — a
projection serves no one. **A later revision supersedes an earlier one, committee by
committee:** a role a later revision drops from a committee it prints ends inside the window
from the last revision printing it to the eve of the one dropping it (``dated``, the window's
near edge ``valid_to_earliest``). A revision never ends a role on a committee it does not
print, so a partial "changes" document (SDC 2025) ends only what it reprints. A role printed
again after a revision dropped it is refused (``reprojected``): its span key is taken. A
revision first seen on or after day one projects nothing (``after_day_one``).

**Exact or refused, never fuzzy** (#650, #643), within the revision's chamber and biennium:

- **the committee** by its name, folded for case, spacing and punctuation only, against the
  biennium's WSL roster (``conformed.printed_names``). A committee declared provisional
  (#722, ``usa_wa_common.orgs.PROVISIONAL_COMMITTEES``: HDC's four new committees and SDC's
  Housing & Local Government) binds to its provisional org instead, before and after WSL
  lists it, so no role re-keys at adoption. Any other committee WSL has not listed is
  refused (``committee_not_listed``) and named. The chair of Senate Rules is the Lt. Governor's
  by rule (``presiding_officer``): the 2027-28 President opens on day one (#695);
- **the member, on a slate** (a first name printed) by the first name **and** the surname,
  folded for case, accents and punctuation. Two forms join and are logged
  (``projected_name_form_match``): a first name that is the first of the member's WSL first
  names (``Monica Stonier``, WSL ``Monica Jurado``), and #713's surname part, only where
  the whole surname names no member of the chamber (``Kim Harless``, WSL ``Harless Felix``).
  A surname that matches with no first name that does is refused
  (``first_name_unmatched``), unless a curated alias (:data:`PROJECTED_NAME_ALIASES`) names
  the member. A city is printed and staged, never matched on;
- **the member, in a table** (surnames only) by #675's rule: the surname, and the printed
  initial wherever one is printed (``name_ambiguous`` where neither tells two apart).

The join reads the projected biennium's WSL listing, which #600's member-elects are on; the
build reads it before :func:`~usa_wa_pipeline.conformed.spans.without_future_bienniums`, as
``conformed.elect`` does. A district is never read, so an over-listed one (#599) never makes
the join pick. Every row that builds nothing is refused and named (:class:`ProjectedReport`).

**Confirmation** (:func:`confirm_projections`). Once the day-one Journals are read, each
projected role is matched to the officer role the chamber adopted (650b): ``confirmed``
(same member, title, committee and qualifier; a provisional committee is matched through
WSL's committee of the same name that biennium), ``qualifier_differs`` (SDC prints Early
Learning & K-12's vice chairs unqualified, the Journal qualifies them), ``unconfirmed``. A
biennium with no adopted officer yet is ``pending``.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from clearinghouse_core.logging import get_logger
from clearinghouse_domain_legislative.boundary_basis import BASIS_DATED
from clearinghouse_domain_legislative.membership_types import MEMBERSHIP_PRINCIPAL
from clearinghouse_domain_legislative.span_kinds import PROJECTED_OFFICER_KIND
from clearinghouse_domain_legislative.tenure_spans import TenureSpan
from usa_wa_adapter_legislature.caucus.coverage import CAUCUSES, HDC
from usa_wa_adapter_legislature.role_keys import (
    committee_officer_role_source_id,
    committee_officer_span_discriminator,
    parse_committee_officer_span_discriminator,
)
from usa_wa_common.elections import general_election_day
from usa_wa_common.legislative_calendar import WA_TERMS
from usa_wa_common.names import fold_token, surname_parts
from usa_wa_common.orgs import PROVISIONAL_COMMITTEES
from usa_wa_pipeline.conformed import printed_names
from usa_wa_pipeline.conformed.cells import day as _day
from usa_wa_pipeline.conformed.cells import text as _text
from usa_wa_pipeline.stubs import named

logger = get_logger(__name__)

REFUSAL_COMMITTEE_NOT_LISTED = printed_names.REFUSAL_COMMITTEE_NOT_LISTED
REFUSAL_COMMITTEE_AMBIGUOUS = printed_names.REFUSAL_COMMITTEE_AMBIGUOUS
REFUSAL_PRESIDING_OFFICER = printed_names.REFUSAL_PRESIDING_OFFICER
REFUSAL_MEMBER_NOT_LISTED = printed_names.REFUSAL_MEMBER_NOT_LISTED
REFUSAL_NAME_AMBIGUOUS = printed_names.REFUSAL_NAME_AMBIGUOUS
#: A slate's surname names a member whose first name the printed one is not.
REFUSAL_FIRST_NAME_UNMATCHED = "first_name_unmatched"
#: A revision first seen on or after day one: the chamber has voted; nothing is projected.
REFUSAL_AFTER_DAY_ONE = "after_day_one"
#: A role printed again after a revision dropped it: the span key is the first stretch's.
REFUSAL_REPROJECTED = "reprojected"
#: Every refusal the build names, staging's included.
REFUSALS = (
    REFUSAL_COMMITTEE_NOT_LISTED,
    REFUSAL_COMMITTEE_AMBIGUOUS,
    REFUSAL_PRESIDING_OFFICER,
    REFUSAL_MEMBER_NOT_LISTED,
    REFUSAL_NAME_AMBIGUOUS,
    REFUSAL_FIRST_NAME_UNMATCHED,
    REFUSAL_AFTER_DAY_ONE,
    REFUSAL_REPROJECTED,
    "title_unrecognized",
    "line_unplaced",
    "listed_twice",
)

#: How a slate's name joined, where not exactly (logged, counted).
FORM_FIRST_NAME_TOKEN = "first_name_token"  # noqa: S105 — a name form, not a secret
FORM_SURNAME_PART = "surname_part"
FORM_ALIAS = "alias"

#: Curated: ``(biennium, chamber, printed name folded token by token) → WSL MemberId``, for a
#: member a caucus prints under a name WSL spells otherwise. Never a rule, each one checked.
#:
#: - ``Shelly Kloba`` (HDC slate, 2026-12-07; Business & Economic Development, Vice Chair) is
#:   WSL 26168, ``Shelley Kloba``: the House's only Kloba in every listing since 2017-18, and
#:   the ``Kloba`` who signs 2023-24 Regulated Substances & Gaming reports as Co-Chair.
PROJECTED_NAME_ALIASES: dict[tuple[str, str, str], str] = {
    ("2027-28", "House", "shelly kloba"): "26168",
}


@dataclass(frozen=True)
class CaucusDecision:
    """A caucus's Committee-on-Committees vote, dated by a source that states it: the day,
    and the ``(source, resource_id)`` of the raw-store resource that states it. It dates the
    slate the caucus first printed, and nothing a later revision adds."""

    decided: date
    source: str
    resource_id: str

    @property
    def wire(self) -> tuple[str, str]:
        """The citation the spans it dates carry."""
        return (self.source, self.resource_id)


#: Curated (#727): ``(caucus, biennium) → the decision``, where a captured source dates it.
#: Never a rule and never parsed (AGENTS.md: no parser keyed on an exact upstream string);
#: each one read and checked. A re-dated or replaced slate changes nothing until an operator
#: curates a new entry, so the start holds night to night.
#:
#: - **HDC 2027-28, 2026-12-04.** The per-member release (captured 2026-12-08, stages no
#:   rows) is dated "December 7, 2026", a Monday, and says "Last Friday, the House elected
#:   chairs and vice-chairs for the 2027 legislative session". Neither slate prints a date.
CAUCUS_DECISIONS: dict[tuple[str, str], CaucusDecision] = {
    (HDC.code, "2027-28"): CaucusDecision(
        date(2026, 12, 4),
        HDC.slug,
        "coc:2027-28:2026-12-08:e8f820e7f6df:blog/2026/12/07/"
        "rep-cortes-elected-to-chair-new-business-economic-development-committee",
    ),
}
#: The decisions table's shape, as a build reads it.
Decisions = Mapping[tuple[str, str], CaucusDecision]

#: #722: ``(biennium, chamber, folded name) → id`` of each declared provisional committee.
_PROVISIONAL: dict[tuple[str, str, str | None], str] = {
    (c.biennium, c.agency, printed_names.name_key(c.printed_name)): c.source_id
    for c in PROVISIONAL_COMMITTEES.values()
}

#: Each projected kind → the officer kind the chamber adopts.
_ADOPTED_KIND = {projected: officer for officer, projected in PROJECTED_OFFICER_KIND.items()}

#: One printed role: (caucus, biennium, chamber, committee key, name, officer kind, qualifier).
RoleKey = tuple[str, str, str, str, str, str, str | None]
#: One committee a caucus prints: (caucus, biennium, chamber, committee key).
CommitteeKey = tuple[str, str, str, str]
#: Members by (biennium, chamber): member id → (folded surname, folded first, raw names).
_Members = dict[tuple[str, str], dict[str, tuple[str, str, str, str]]]


@dataclass
class ProjectedReport:
    """What the build did with each staged proposed officer: per caucus, the revisions read,
    rows staged, spans built (and dated by a curated decision) and rows refused (by reason,
    each by name); the slate names
    that joined by a logged form; the roles a later revision dropped; and, once the day-one
    Journals are read, each projection's confirmation."""

    staged: Counter = field(default_factory=Counter)
    built: Counter = field(default_factory=Counter)
    decided: Counter = field(default_factory=Counter)
    revisions: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    bienniums: set[str] = field(default_factory=set)
    refused: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    refusals: list[dict[str, Any]] = field(default_factory=list)
    name_forms: Counter = field(default_factory=Counter)
    superseded: list[dict[str, Any]] = field(default_factory=list)
    confirmation: Counter = field(default_factory=Counter)
    unconfirmed: list[dict[str, Any]] = field(default_factory=list)

    def refuse(self, row: dict[str, Any], reason: str) -> None:
        """Count and name one staged row that builds nothing."""
        caucus = str(row["caucus"])
        self.refused[caucus][reason] += 1
        self.refusals.append(
            {
                "caucus": caucus,
                "biennium": _text(row.get("biennium")),
                "chamber": _text(row.get("chamber")),
                "seen_on": _day(row.get("seen_on")),
                "resource_id": _text(row.get("resource_id")),
                "committee_name": _text(row.get("committee_name")),
                "printed_name": _text(row.get("printed_name")),
                "position": _text(row.get("position")),
                "reason": reason,
            }
        )

    def counters(self, *, sample: int | None = None) -> dict[str, Any]:
        """The report as plain data; ``sample`` bounds the named lists for a log line."""
        caucuses = sorted(set(self.staged) | set(self.revisions))
        present: dict[str, set[str]] = defaultdict(set)
        for caucus, revisions in self.revisions.items():
            for resource_id in revisions:
                present[resource_id.split(":")[1]].add(caucus)
        codes = {c.code for c in CAUCUSES}
        return {
            "staged": sum(self.staged.values()),
            "built": sum(self.built.values()),
            "decided": dict(sorted(self.decided.items())),
            "refused": len(self.refusals),
            "superseded": len(self.superseded),
            "name_forms": dict(sorted(self.name_forms.items())),
            "caucuses": {
                c: {
                    "revisions": len(self.revisions.get(c, ())),
                    "staged": self.staged[c],
                    "built": self.built[c],
                    "refused": dict(sorted(self.refused[c].items())),
                }
                for c in caucuses
            },
            "without_revision": {
                b: sorted(codes - present.get(b, set())) for b in sorted(self.bienniums)
            },
            "confirmation": dict(sorted(self.confirmation.items())),
            "refusals": self.refusals if sample is None else self.refusals[:sample],
            "superseded_roles": self.superseded if sample is None else self.superseded[:sample],
            "unconfirmed": self.unconfirmed if sample is None else self.unconfirmed[:sample],
        }


def _folded_name(printed: str) -> str:
    return " ".join(fold_token(token) for token in printed.split())


def _committee_key(row: dict[str, Any]) -> CommitteeKey:
    name = printed_names.name_key(_text(row.get("committee_name")) or "") or ""
    return (str(row["caucus"]), str(row["biennium"]), str(row["chamber"]), name)


def _role_key(row: dict[str, Any]) -> RoleKey:
    return (
        *_committee_key(row),
        _folded_name(_text(row.get("printed_name")) or ""),
        str(row["officer_kind"]),
        _text(row.get("qualifier_slug")),
    )


def _members(sponsors: Iterable[dict[str, Any]]) -> _Members:
    index: _Members = defaultdict(dict)
    for row in sponsors:
        biennium, agency, member = (_text(row.get(c)) for c in ("biennium", "agency", "member_id"))
        last, first = _text(row.get("last_name")) or "", _text(row.get("first_name")) or ""
        if biennium and agency and member and fold_token(last):
            index[(biennium, agency)][member] = (fold_token(last), fold_token(first), last, first)
    return index


def _first_matches(printed: str, first: str, raw_first: str) -> str | None:
    """``""`` where the printed first name is the member's, the form where it is the first
    of the member's first names, else ``None``."""
    if printed == first:
        return ""
    tokens = raw_first.split()
    if len(tokens) > 1 and fold_token(tokens[0]) == printed:
        return FORM_FIRST_NAME_TOKEN
    return None


def _slate_member(
    row: dict[str, Any], members: _Members
) -> tuple[str | None, str | None, str | None]:
    """``(member id, refusal, form)`` for a slate's name: first name and surname."""
    biennium, chamber = str(row["biennium"]), str(row["chamber"])
    listed = members.get((biennium, chamber), {})
    alias = PROJECTED_NAME_ALIASES.get(
        (biennium, chamber, _folded_name(_text(row.get("printed_name")) or ""))
    )
    if alias is not None and alias in listed:
        return alias, None, FORM_ALIAS
    surname, first = (
        fold_token(_text(row.get("surname")) or ""),
        fold_token(_text(row.get("first_name")) or ""),
    )
    whole = {m: v for m, v in listed.items() if v[0] == surname}
    matched = whole or {
        m: v for m, v in listed.items() if surname and surname in surname_parts(v[2])
    }
    if not matched:
        return None, REFUSAL_MEMBER_NOT_LISTED, None
    found: dict[str, str] = {}
    for member, (_, folded_first, _, raw_first) in matched.items():
        form = _first_matches(first, folded_first, raw_first)
        if form is not None:
            found[member] = form if whole else FORM_SURNAME_PART
    if not found:
        return None, REFUSAL_FIRST_NAME_UNMATCHED, None
    if len(found) > 1:
        return None, REFUSAL_NAME_AMBIGUOUS, None
    ((member, form),) = found.items()
    return member, None, form or None


def _member(
    row: dict[str, Any], members: _Members, table: printed_names.MemberIndex
) -> tuple[str | None, str | None, str | None]:
    if _text(row.get("first_name")):
        return _slate_member(row, members)
    member, refusal = printed_names.member_for(row, table, aliases={})
    return member, refusal, None


@dataclass
class _Stretch:
    """One printed role's run of revisions: the rows printing it, and the revision that
    dropped it, if one did."""

    rows: list[dict[str, Any]]
    added_after: dict[str, Any] | None = None
    dropped_by: dict[str, Any] | None = None


#: A committee printing on one day: (committee key, first-seen day).
_Day = tuple[CommitteeKey, date]


def _stretches(
    rows: list[dict[str, Any]], report: ProjectedReport, unread: set[_Day]
) -> dict[RoleKey, _Stretch]:
    """Each printed role's stretch, committee by committee, **day by day** (CR 1): nothing
    orders two revisions first seen on one day, so a role any of them prints stands that day,
    and a day drops a role only when it prints the committee and none of its revisions names
    the role. A day holding a row staging refused (``unread``) drops nothing on that
    committee (CR 2): an unread printing is no omission. A day stands for its first revision
    by id. A role printed again after a day dropped it is refused."""
    days: dict[CommitteeKey, dict[date, dict[str, Any]]] = defaultdict(dict)
    by_role: dict[RoleKey, dict[date, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for row in rows:
        revision = {"resource_id": str(row["resource_id"]), "seen_on": _day(row["seen_on"])}
        held = days[_committee_key(row)]
        first = held.get(revision["seen_on"])
        if first is None or revision["resource_id"] < first["resource_id"]:
            held[revision["seen_on"]] = revision
        by_role[_role_key(row)][revision["seen_on"]].append(row)
    out: dict[RoleKey, _Stretch] = {}
    for key, printed in by_role.items():
        committee = key[:4]
        stretch: _Stretch | None = None
        before: dict[str, Any] | None = None
        for day in sorted(days[committee]):
            day_rows = sorted(printed.get(day, ()), key=lambda r: str(r["resource_id"]))
            if day_rows and stretch is not None and stretch.dropped_by is not None:
                for row in day_rows:
                    report.refuse(row, REFUSAL_REPROJECTED)
            elif day_rows:
                stretch = stretch or _Stretch(rows=[], added_after=before)
                stretch.rows.extend(day_rows)
            elif (committee, day) in unread:
                continue
            elif stretch is None:
                before = days[committee][day]
            elif stretch.dropped_by is None:
                stretch.dropped_by = days[committee][day]
        if stretch is not None:
            out[key] = stretch
    return out


def _floor(stretch: _Stretch) -> date:
    """The earliest the caucus can have voted the role: general election day, or the day
    after the last revision printing its committee without it."""
    biennium = str(stretch.rows[0]["biennium"])
    floor = general_election_day(WA_TERMS.start(biennium).year - 1)
    if stretch.added_after is not None:
        floor = max(floor, _day(stretch.added_after["seen_on"]) + timedelta(days=1))
    return floor


#: A caucus's slate in one biennium: (caucus, biennium).
_Slate = tuple[str, str]


def _first_printings(rows: list[dict[str, Any]], unread: set[_Day]) -> dict[_Slate, date]:
    """Each caucus's first printing day per biennium, read or not."""
    days = [(str(r["caucus"]), str(r["biennium"]), _day(r["seen_on"])) for r in rows]
    days += [(committee[0], committee[1], day) for committee, day in unread]
    first: dict[_Slate, date] = {}
    for caucus, biennium, day in days:
        if (caucus, biennium) not in first or day < first[(caucus, biennium)]:
            first[(caucus, biennium)] = day
    return first


def _decision(
    stretch: _Stretch, decisions: Decisions, first_printed: dict[_Slate, date]
) -> CaucusDecision | None:
    """The curated decision dating this role: only where the caucus's first printing names
    it (CR 1: a role first read later may have been voted later) and its window holds the
    day (a role printed before it keeps its window)."""
    first = stretch.rows[0]
    slate = (str(first["caucus"]), str(first["biennium"]))
    decision, first_seen = decisions.get(slate), _day(first["seen_on"])
    if decision is None or first_seen != first_printed.get(slate):
        return None
    if not _floor(stretch) <= decision.decided <= first_seen:
        return None
    return decision


def _span(
    stretch: _Stretch, committee: str, member: str, decision: CaucusDecision | None
) -> TenureSpan:
    first, last = stretch.rows[0], stretch.rows[-1]
    biennium = str(first["biennium"])
    first_seen = _day(first["seen_on"])
    valid_from = decision.decided if decision else min(_floor(stretch), first_seen)
    eve = WA_TERMS.start(biennium) - timedelta(days=1)
    end_window: date | None = None
    if stretch.dropped_by is not None:
        valid_to = stretch.dropped_by["seen_on"] - timedelta(days=1)
        end_window = _day(last["seen_on"])
    else:
        valid_to = eve
    return TenureSpan(
        member_id=member,
        kind=PROJECTED_OFFICER_KIND[str(first["officer_kind"])],
        discriminator=committee_officer_span_discriminator(
            committee, _text(first.get("qualifier_slug"))
        ),
        start_biennium=biennium,
        end_biennium=biennium,
        valid_from=valid_from,
        valid_to=valid_to,
        is_active=False,
        start_basis=BASIS_DATED,
        end_basis=BASIS_DATED,
        start_window_end=first_seen if not decision and first_seen != valid_from else None,
        end_window_start=end_window,
        terms=WA_TERMS,
        first_sighted=first_seen,
        last_sighted=_day(last["seen_on"]),
        membership_type=_text(last.get("membership_type")) or MEMBERSHIP_PRINCIPAL,
    )


def _projectable(
    rows: Iterable[dict[str, Any]], report: ProjectedReport
) -> tuple[list[dict[str, Any]], set[_Day]]:
    """The rows a projection can be built from, and the committee days a staged refusal
    leaves unread: staged refusals and revisions first seen on or after day one are refused
    and named."""
    kept = []
    unread: set[_Day] = set()
    for row in rows:
        caucus, biennium = str(row["caucus"]), str(row["biennium"])
        report.staged[caucus] += 1
        report.bienniums.add(biennium)
        report.revisions[caucus].add(str(row["resource_id"]))
        if _text(row.get("refusal")):
            report.refuse(row, str(row["refusal"]))
            unread.add((_committee_key(row), _day(row["seen_on"])))
            continue
        if _day(row["seen_on"]) >= WA_TERMS.start(biennium):
            report.refuse(row, REFUSAL_AFTER_DAY_ONE)
            continue
        kept.append(row)
    return kept, unread


def _provisional(row: dict[str, Any]) -> str | None:
    """The declared provisional committee a row prints (#722), if it prints one."""
    name = printed_names.name_key(_text(row.get("committee_name")) or "")
    return _PROVISIONAL.get((str(row["biennium"]), str(row["chamber"]), name))


def _committee(
    row: dict[str, Any], committees: printed_names.CommitteeIndex
) -> tuple[str | None, str | None]:
    """``(committee id, refusal)``: the provisional committee a row prints, whatever WSL
    lists, so a role never re-keys at adoption (#722); else WSL's committee of that name."""
    provisional = _provisional(row)
    if provisional is not None:
        return provisional, None
    return printed_names.committee_for(row, committees, curated={})


def _join(
    row: dict[str, Any],
    committees: printed_names.CommitteeIndex,
    members: _Members,
    table: printed_names.MemberIndex,
) -> tuple[str | None, str | None, str | None, str | None]:
    """``(committee id, member id, refusal, name form)`` for a stretch's latest row."""
    committee, refusal = _committee(row, committees)
    if committee is None:
        return None, None, refusal or REFUSAL_COMMITTEE_NOT_LISTED, None
    if printed_names.presiding_chair(row):
        return None, None, REFUSAL_PRESIDING_OFFICER, None
    member, refusal, form = _member(row, members, table)
    if member is None:
        return None, None, refusal or REFUSAL_MEMBER_NOT_LISTED, None
    return committee, member, None, form


def _built(
    rows: Iterable[dict[str, Any]],
    sponsors: Iterable[dict[str, Any]],
    committees: Iterable[dict[str, Any]],
    report: ProjectedReport,
    decisions: Decisions,
) -> list[tuple[TenureSpan, _Stretch, CaucusDecision | None]]:
    """Every projection the rows evidence, each with the stretch of rows it was built from
    and the curated decision that dates it, if one does. A stub lists no one (#755)."""
    sponsors = named(sponsors)
    members, table = _members(sponsors), printed_names.member_index(sponsors)
    committee_index = printed_names.committee_index(committees)
    built: list[tuple[TenureSpan, _Stretch, CaucusDecision | None]] = []
    kept, unread = _projectable(rows, report)
    first_printed = _first_printings(kept, unread)
    for stretch in _stretches(kept, report, unread).values():
        latest = stretch.rows[-1]
        committee, member, refusal, form = _join(latest, committee_index, members, table)
        if committee is None or member is None:
            for row in stretch.rows:
                report.refuse(row, refusal or REFUSAL_MEMBER_NOT_LISTED)
            continue
        if form is not None:
            report.name_forms[form] += 1
            logger.info(
                "projected_name_form_match",
                extra={
                    "printed_name": _text(latest.get("printed_name")),
                    "member_id": member,
                    "form": form,
                    "resource_id": _text(latest.get("resource_id")),
                },
            )
        decision = _decision(stretch, decisions, first_printed)
        span = _span(stretch, committee, member, decision)
        report.built[str(latest["caucus"])] += 1
        if decision is not None:
            report.decided[str(latest["caucus"])] += 1
        if stretch.dropped_by is not None:
            report.superseded.append(
                {
                    "member_id": member,
                    "kind": span.kind,
                    "discriminator": span.discriminator,
                    "valid_to": span.valid_to,
                    "dropped_by": stretch.dropped_by["resource_id"],
                }
            )
        built.append((span, stretch, decision))
    return built


def build_projected_spans(
    rows: Iterable[dict[str, Any]],
    *,
    sponsors: Iterable[dict[str, Any]],
    committees: Iterable[dict[str, Any]],
    report: ProjectedReport | None = None,
    decisions: Decisions | None = None,
) -> list[TenureSpan]:
    """Every projected officer span the staged proposals evidence, ordered like the other
    families. ``report`` (a caller that reports passes one) receives the counts and every
    refusal by name; ``decisions`` defaults to :data:`CAUCUS_DECISIONS`."""
    report = report if report is not None else ProjectedReport()
    decisions = CAUCUS_DECISIONS if decisions is None else decisions
    spans = [span for span, _, _ in _built(rows, sponsors, committees, report, decisions)]
    spans.sort(key=lambda s: (s.member_id, s.kind, s.discriminator, s.start_biennium))
    return spans


#: ``(member id, kind, discriminator, start biennium)``: a projected span's identity.
SpanKey = tuple[str, str, str, str]


def projected_wires(
    rows: Iterable[dict[str, Any]],
    *,
    sponsors: Iterable[dict[str, Any]],
    committees: Iterable[dict[str, Any]],
    decisions: Decisions | None = None,
) -> dict[SpanKey, set[tuple[str, str]]]:
    """Each projected span → the ``(source, resource_id)`` of every revision that printed it,
    and of the decision that dates it (#727): its citations (``conformed.citations``), from
    the same join that built it."""
    decisions = CAUCUS_DECISIONS if decisions is None else decisions
    built = _built(rows, sponsors, committees, ProjectedReport(), decisions)
    return {
        (span.member_id, span.kind, span.discriminator, span.start_biennium): {
            (str(row["source"]), str(row["resource_id"])) for row in stretch.rows
        }
        | ({decision.wire} if decision is not None else set())
        for span, stretch, decision in built
    }


def provisional_wires(rows: Iterable[dict[str, Any]]) -> dict[str, tuple[str, str]]:
    """Each declared provisional committee → the ``(source, resource_id)`` of the caucus
    revision that first prints it (#722): the org's citation. A day's revisions have no
    order, so its first by id stands. A row staging refused still prints its committee."""
    first: dict[str, tuple[date, str, str]] = {}
    for row in rows:
        committee = _provisional(row)
        if committee is None:
            continue
        printing = (_day(row["seen_on"]), str(row["resource_id"]), str(row["source"]))
        first[committee] = min(printing, first.get(committee, printing))
    return {
        committee: (source, resource_id)
        for committee, (_, resource_id, source) in sorted(first.items())
    }


def projected_qualifiers(
    rows: Iterable[dict[str, Any]], *, committees: Iterable[dict[str, Any]]
) -> dict[str, tuple[str, str | None]]:
    """Each qualified projected role's key → ``(qualifier, None)`` as the caucus prints it, so
    the ``roles`` dimension names it ``Vice Chair-elect, Operating`` (no printed title: the
    projected name is ours, the qualifier the source's). The latest revision printing it
    wins; a row whose committee is neither listed nor declared provisional names nothing."""
    index = printed_names.committee_index(committees)
    latest: dict[str, tuple[date, str]] = {}
    for row in rows:
        kind, qualifier, slug = (
            _text(row.get("officer_kind")),
            _text(row.get("qualifier")),
            _text(row.get("qualifier_slug")),
        )
        if (
            _text(row.get("refusal"))
            or kind not in PROJECTED_OFFICER_KIND
            or not (qualifier and slug)
        ):
            continue
        committee, _ = _committee(row, index)
        if committee is None:
            continue
        key = committee_officer_role_source_id(
            PROJECTED_OFFICER_KIND[kind], committee_officer_span_discriminator(committee, slug)
        )
        seen = _day(row.get("seen_on")) or date.min
        if key not in latest or (seen, qualifier) > latest[key]:
            latest[key] = (seen, qualifier)
    return {key: (qualifier, None) for key, (_, qualifier) in sorted(latest.items())}


def _adopted_committee(committee: str, index: printed_names.CommitteeIndex) -> str:
    """The id the chamber's officers sit on: a provisional committee's is WSL's of the same
    name that biennium, where it lists exactly one (#722); any other is its own."""
    declared = PROVISIONAL_COMMITTEES.get(committee)
    if declared is None:
        return committee
    name = printed_names.name_key(declared.printed_name) or ""
    listed = index.get((declared.biennium, declared.agency, name), set())
    return next(iter(listed)) if len(listed) == 1 else committee


def confirm_projections(
    spans: Iterable[TenureSpan],
    *,
    officers: Iterable[TenureSpan],
    committees: Iterable[dict[str, Any]],
    report: ProjectedReport,
) -> None:
    """Match each projected span to the officer role its chamber adopted (650b), counting
    ``confirmed`` / ``qualifier_differs`` / ``unconfirmed`` (the last two named), or
    ``pending`` while the biennium has no adopted officer at all. ``committees`` (WSL's
    rosters) names the adopted committee a provisional one became."""
    index = printed_names.committee_index(committees)
    adopted: dict[tuple[str, str, str, str], set[str | None]] = defaultdict(set)
    bienniums: set[str] = set()
    for span in officers:
        if span.kind in PROJECTED_OFFICER_KIND:
            committee, slug = parse_committee_officer_span_discriminator(span.discriminator)
            adopted[(span.start_biennium, span.member_id, span.kind, committee)].add(slug)
            bienniums.add(span.start_biennium)
    for span in spans:
        if span.start_biennium not in bienniums:
            report.confirmation["pending"] += 1
            continue
        committee, slug = parse_committee_officer_span_discriminator(span.discriminator)
        held = adopted.get(
            (
                span.start_biennium,
                span.member_id,
                _ADOPTED_KIND[span.kind],
                _adopted_committee(committee, index),
            )
        )
        if held is not None and slug in held:
            report.confirmation["confirmed"] += 1
            continue
        outcome = "qualifier_differs" if held is not None else "unconfirmed"
        report.confirmation[outcome] += 1
        report.unconfirmed.append(
            {
                "member_id": span.member_id,
                "kind": span.kind,
                "discriminator": span.discriminator,
                "outcome": outcome,
            }
        )
    report.unconfirmed.sort(key=lambda u: (u["member_id"], u["kind"], u["discriminator"]))
