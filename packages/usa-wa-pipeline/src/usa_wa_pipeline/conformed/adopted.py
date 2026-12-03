"""Adopted committee officers (#675): a day-one Journal's printed names → WSL ids.

``stg_journal_committee_officers`` holds what each Journal's standing issue prints: a
committee's name, a member's surname with the initials that tell two members apart, a title.
This joins each row to the committee's WSL ``Id`` and the member's WSL ``MemberId``, so the
officer build (``conformed.officers``) can fold an adoption and the CAS sightings of the same
role, holder and biennium into one tenure.

**Exact or refused, never fuzzy** (#650, #643). Both joins are within the row's chamber and
biennium:

- **the committee** by its name, folded for case, spacing and punctuation only (the fold
  the qualifier key uses), against that biennium's WSL roster. The Journal names a committee
  as it was on day one and WSL as it is today, so a committee renamed since joins through
  :data:`DAY_ONE_COMMITTEES`, curated;
- **the member** by surname, folded for case, accents and punctuation only, against that
  biennium's sponsor roster, and by the first printed initial wherever the Journal prints
  one. A member renamed since day one joins through :data:`PRINTED_NAME_ALIASES`, curated.

Every row that joins nothing is refused and named (:class:`AdoptionReport`):

- a staging refusal, kept as staged (``title_unrecognized``, ``size_mismatch``, …);
- ``committee_not_listed`` / ``committee_ambiguous`` — no roster committee, or several,
  under the name;
- ``presiding_officer`` — the adopted chair of a committee its chamber's presiding officer
  chairs by rule (:data:`PRESIDING_OFFICER_CHAIRS`): no member, whatever name is printed;
- ``member_not_listed`` / ``name_ambiguous`` — no member, or several, under the name.

A title staged as deliberately no officer (``not_an_officer``) is counted apart, under
``excluded``, as the CAS build counts it. The officer build adds its own refusals to the same
report (``conformed.officers``), and counts what each joined adoption did.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from usa_wa_adapter_legislature.role_keys import qualifier_slug
from usa_wa_common.names import fold_token
from usa_wa_pipeline.conformed.cells import day as _day
from usa_wa_pipeline.conformed.cells import text as _text

REFUSAL_COMMITTEE_NOT_LISTED = "committee_not_listed"
REFUSAL_COMMITTEE_AMBIGUOUS = "committee_ambiguous"
REFUSAL_PRESIDING_OFFICER = "presiding_officer"
REFUSAL_MEMBER_NOT_LISTED = "member_not_listed"
REFUSAL_NAME_AMBIGUOUS = "name_ambiguous"
#: Not a refusal: a title staged as deliberately no officer (a budget cabinet, #650).
EXCLUDED_NOT_AN_OFFICER = "not_an_officer"

#: Curated: ``(biennium, chamber, day-one name, folded) → WSL committee Id``, for a committee
#: WSL renamed after the Journal adopted it. WSL's roster carries today's name only.
#:
#: - Senate ``Business, Financial Services & Trade`` (adopted 2025-01-13, ``sj_25_001``) is
#:   WSL ``29195``, now ``Business, Trade & Economic Development``: the same chair, vice chair
#:   and ranking member sign its reports from 2025-01-22 (Kauffman, Cortes, Dozier).
DAY_ONE_COMMITTEES: dict[tuple[str, str, str], str] = {
    ("2025-26", "Senate", "business-financial-services-and-trade"): "29195",
}

#: Curated: ``(biennium, chamber, printed surname, folded) → WSL MemberId``, for a member the
#: Journal prints under a name the sponsors wire no longer carries.
#:
#: - House ``Caldier`` (2025-26) is WSL ``20760``, now listed as Michelle Valdez:
#:   ``MemberId`` 20760 signs House Health Care & Wellness reports as ``Caldier`` 59 times
#:   under the adopted title, then as ``Valdez`` (measured 2026-12-03, #675).
PRINTED_NAME_ALIASES: dict[tuple[str, str, str], str] = {
    ("2025-26", "House", "caldier"): "20760",
}

#: ``(chamber, committee name, folded)``: a committee whose chair is its chamber's presiding
#: officer by rule, never a member adopted to it. The Lt. Governor chairs Senate Rules
#: (Senate Rule 50) and is no senator (#479, #644); the Journal prints the surname alone.
PRESIDING_OFFICER_CHAIRS = frozenset({("Senate", "rules")})

_CHAIR_KIND = "committee-chair"


@dataclass
class AdoptionReport:
    """What the build did with each staged adoption, per Journal: how many were staged,
    joined to ids, and refused (by reason, each by name); and what each joined one did to a
    tenure — ``dated`` its start, of which ``journal_only`` had no CAS sighting, or was
    ``kept_observed`` because a sighting came before it."""

    staged: Counter = field(default_factory=Counter)
    joined: Counter = field(default_factory=Counter)
    dated: Counter = field(default_factory=Counter)
    journal_only: Counter = field(default_factory=Counter)
    kept_observed: Counter = field(default_factory=Counter)
    excluded: Counter = field(default_factory=Counter)
    refused: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    refusals: list[dict[str, Any]] = field(default_factory=list)
    #: Journals read from an issue other than their latest, which read no list.
    not_latest: set[str] = field(default_factory=set)

    def refuse(self, row: dict[str, Any], reason: str) -> None:
        """Count and name one adoption that dates nothing. ``row`` is staged or joined."""
        journal = str(row["journal"])
        self.refused[journal][reason] += 1
        self.refusals.append(
            {
                "journal": journal,
                "biennium": _text(row.get("biennium")),
                "chamber": _text(row.get("chamber")) or _text(row.get("committee_agency")),
                "committee_name": _text(row.get("committee_name")),
                "printed_name": _text(row.get("printed_name")) or _text(row.get("name")),
                "position": _text(row.get("position")),
                "reason": reason,
            }
        )

    def counters(self, *, sample: int | None = None) -> dict[str, Any]:
        """The report as plain data: per-Journal counts, and the refusals — the first
        ``sample`` of them when a nightly log line must stay bounded."""
        journals = sorted(
            set(self.staged)
            | set(self.excluded)
            | set(self.refused)
            | set(self.dated)
            | set(self.kept_observed)
        )
        return {
            "staged": sum(self.staged.values()),
            "joined": sum(self.joined.values()),
            "dated": sum(self.dated.values()),
            "journal_only": sum(self.journal_only.values()),
            "kept_observed": sum(self.kept_observed.values()),
            "refused": len(self.refusals),
            "journals": {
                j: {
                    "staged": self.staged[j],
                    "joined": self.joined[j],
                    "dated": self.dated[j],
                    "journal_only": self.journal_only[j],
                    "kept_observed": self.kept_observed[j],
                    "refused": dict(sorted(self.refused[j].items())),
                    "excluded": self.excluded[j],
                }
                for j in journals
            },
            "not_latest": sorted(self.not_latest),
            "refusals": self.refusals if sample is None else self.refusals[:sample],
        }


def _name_key(name: str) -> str | None:
    """A committee's name folded for case, spacing and punctuation; ``None`` if nothing
    is left to key on."""
    try:
        return qualifier_slug(name)
    except ValueError:
        return None


def _committee_index(
    committees: Iterable[dict[str, Any]],
) -> dict[tuple[str, str, str], set[str]]:
    """``(biennium, chamber, folded name) → the WSL committee ids under it``."""
    index: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for row in committees:
        biennium, agency = _text(row.get("biennium")), _text(row.get("agency"))
        committee, key = _text(row.get("committee_id")), _name_key(_text(row.get("name")) or "")
        if biennium and agency and committee and key:
            index[(biennium, agency, key)].add(committee)
    return index


def _member_index(
    sponsors: Iterable[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, tuple[str, str]]]:
    """``(biennium, chamber) → member id → (folded surname, folded first name)``. A
    name-blanked stub lists no one."""
    index: dict[tuple[str, str], dict[str, tuple[str, str]]] = defaultdict(dict)
    for row in sponsors:
        biennium, agency = _text(row.get("biennium")), _text(row.get("agency"))
        member, surname = _text(row.get("member_id")), fold_token(_text(row.get("last_name")) or "")
        if biennium and agency and member and surname:
            first = fold_token(_text(row.get("first_name")) or "")
            index[(biennium, agency)][member] = (surname, first)
    return index


def _committee_for(
    row: dict[str, Any], index: dict[tuple[str, str, str], set[str]]
) -> tuple[str | None, str | None]:
    """``(committee id, refusal)`` — exactly one of them."""
    biennium, chamber = str(row["biennium"]), str(row["chamber"])
    key = _name_key(_text(row.get("committee_name")) or "")
    if key is None:
        return None, REFUSAL_COMMITTEE_NOT_LISTED
    listed = set().union(
        *(ids for (b, a, _), ids in index.items() if (b, a) == (biennium, chamber))
    )
    curated = DAY_ONE_COMMITTEES.get((biennium, chamber, key))
    found = ({curated} & listed) if curated is not None else index.get((biennium, chamber, key))
    if not found:
        return None, REFUSAL_COMMITTEE_NOT_LISTED
    if len(found) > 1:
        return None, REFUSAL_COMMITTEE_AMBIGUOUS
    return next(iter(found)), None


def _member_for(
    row: dict[str, Any], index: dict[tuple[str, str], dict[str, tuple[str, str]]]
) -> tuple[str | None, str | None]:
    """``(member id, refusal)`` — exactly one of them. The surname must match whole; the
    first printed initial must open the member's first name wherever one is printed."""
    biennium, chamber = str(row["biennium"]), str(row["chamber"])
    members = index.get((biennium, chamber), {})
    surname = fold_token(_text(row.get("surname")) or "")
    initial = fold_token(_text(row.get("initials")) or "")[:1]
    if not surname:
        return None, REFUSAL_MEMBER_NOT_LISTED
    found = {
        member
        for member, (last, first) in members.items()
        if last == surname and (not initial or first.startswith(initial))
    }
    alias = PRINTED_NAME_ALIASES.get((biennium, chamber, surname))
    if alias is not None and alias in members:
        found.add(alias)
    if not found:
        return None, REFUSAL_MEMBER_NOT_LISTED
    if len(found) > 1:
        return None, REFUSAL_NAME_AMBIGUOUS
    return next(iter(found)), None


def _joined(row: dict[str, Any], committee: str, member: str) -> dict[str, Any]:
    """A staged adoption with its ids: the shape the officer build folds with a CAS row."""
    return {
        "biennium": str(row["biennium"]),
        "committee_id": committee,
        "committee_agency": str(row["chamber"]),
        "committee_name": _text(row.get("committee_name")),
        "member_id": member,
        "name": _text(row.get("printed_name")),
        "position": _text(row.get("position")),
        "officer_kind": _text(row.get("officer_kind")),
        "qualifier": _text(row.get("qualifier")),
        "qualifier_slug": _text(row.get("qualifier_slug")),
        "membership_type": _text(row.get("membership_type")),
        "adopted_on": _day(row.get("adopted_on")),
        "journal": str(row["journal"]),
        "source": _text(row.get("source")),
        "resource_id": _text(row.get("resource_id")),
    }


def adopt_officers(
    rows: Iterable[dict[str, Any]],
    *,
    sponsors: Iterable[dict[str, Any]],
    committees: Iterable[dict[str, Any]],
    report: AdoptionReport | None = None,
) -> list[dict[str, Any]]:
    """Staged adoptions → the ones that name a WSL committee and member, in staged order.

    ``report`` (a caller that reports passes one) receives the per-Journal counts and every
    refusal. A caller that only needs the joined rows (the roles and citations models) passes
    none."""
    report = report if report is not None else AdoptionReport()
    committee_index, member_index = _committee_index(committees), _member_index(sponsors)
    joined: list[dict[str, Any]] = []
    for row in rows:
        journal = str(row["journal"])
        if row.get("latest_issue") is False:
            report.not_latest.add(journal)
        staged_refusal = _text(row.get("refusal"))
        if staged_refusal == EXCLUDED_NOT_AN_OFFICER:
            report.excluded[journal] += 1
            continue
        report.staged[journal] += 1
        if staged_refusal:
            report.refuse(row, staged_refusal)
            continue
        committee, refusal = _committee_for(row, committee_index)
        if committee is None:
            report.refuse(row, refusal or REFUSAL_COMMITTEE_NOT_LISTED)
            continue
        chair = _text(row.get("officer_kind")) == _CHAIR_KIND
        name_key = _name_key(_text(row.get("committee_name")) or "")
        if chair and (str(row["chamber"]), name_key) in PRESIDING_OFFICER_CHAIRS:
            report.refuse(row, REFUSAL_PRESIDING_OFFICER)
            continue
        member, refusal = _member_for(row, member_index)
        if member is None:
            report.refuse(row, refusal or REFUSAL_MEMBER_NOT_LISTED)
            continue
        report.joined[journal] += 1
        joined.append(_joined(row, committee, member))
    return joined
