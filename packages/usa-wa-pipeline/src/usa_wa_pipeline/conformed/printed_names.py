"""Printed officer names → WSL ids (#675, #678): the joins a printed list shares.

A day-one Journal (``conformed.adopted``) and a telephone directory edition
(``conformed.listed``) both print a committee's name, a member's surname with the initials
that tell two members apart, and a title. Both join them the one way, within the row's
chamber and biennium, **exact or refused, never fuzzy** (#650, #643):

- **the committee** by its name, folded for case, spacing and punctuation only (the fold
  the qualifier key uses), against that biennium's WSL roster, or through the source's own
  curated map where the name printed is not the one WSL carries;
- **the member** by surname, folded for case, accents and punctuation only, against that
  biennium's sponsor roster, and by the first printed initial wherever one is printed, or
  through the source's own curated aliases.

The chair of a committee its chamber's presiding officer chairs by rule
(:data:`PRESIDING_OFFICER_CHAIRS`) is no member, whatever name is printed.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

from usa_wa_adapter_legislature.role_keys import qualifier_slug
from usa_wa_common.names import fold_token
from usa_wa_pipeline.conformed.cells import text as _text
from usa_wa_pipeline.stubs import named

REFUSAL_COMMITTEE_NOT_LISTED = "committee_not_listed"
REFUSAL_COMMITTEE_AMBIGUOUS = "committee_ambiguous"
REFUSAL_PRESIDING_OFFICER = "presiding_officer"
REFUSAL_MEMBER_NOT_LISTED = "member_not_listed"
REFUSAL_NAME_AMBIGUOUS = "name_ambiguous"

#: ``(chamber, committee name, folded)``: a committee whose chair is its chamber's presiding
#: officer by rule, never a member adopted to it. The Lt. Governor chairs Senate Rules
#: (Senate Rule 50) and is no senator (#479, #644); a Journal prints the surname alone.
PRESIDING_OFFICER_CHAIRS = frozenset({("Senate", "rules")})

_CHAIR_KIND = "committee-chair"

#: ``(biennium, chamber, folded name) → WSL committee Id``.
CommitteeMap = Mapping[tuple[str, str, str], str]
CommitteeIndex = dict[tuple[str, str, str], set[str]]
MemberIndex = dict[tuple[str, str], dict[str, tuple[str, str]]]


def name_key(name: str) -> str | None:
    """A committee's name folded for case, spacing and punctuation; ``None`` if nothing
    is left to key on."""
    try:
        return qualifier_slug(name)
    except ValueError:
        return None


def committee_index(committees: Iterable[dict[str, Any]]) -> CommitteeIndex:
    """``(biennium, chamber, folded name) → the WSL committee ids under it``."""
    index: CommitteeIndex = defaultdict(set)
    for row in committees:
        biennium, agency = _text(row.get("biennium")), _text(row.get("agency"))
        committee, key = _text(row.get("committee_id")), name_key(_text(row.get("name")) or "")
        if biennium and agency and committee and key:
            index[(biennium, agency, key)].add(committee)
    return index


def member_index(sponsors: Iterable[dict[str, Any]]) -> MemberIndex:
    """``(biennium, chamber) → member id → (folded surname, folded first name)``. A
    name-blanked stub lists no one (#755: screened on its flag)."""
    index: MemberIndex = defaultdict(dict)
    for row in named(sponsors):
        biennium, agency = _text(row.get("biennium")), _text(row.get("agency"))
        member, surname = _text(row.get("member_id")), fold_token(_text(row.get("last_name")) or "")
        if biennium and agency and member and surname:
            first = fold_token(_text(row.get("first_name")) or "")
            index[(biennium, agency)][member] = (surname, first)
    return index


def committee_for(
    row: dict[str, Any], index: CommitteeIndex, *, curated: CommitteeMap
) -> tuple[str | None, str | None]:
    """``(committee id, refusal)`` — exactly one of them. A curated name joins only the id
    it names, and only where the biennium's roster lists that id."""
    biennium, chamber = str(row["biennium"]), str(row["chamber"])
    key = name_key(_text(row.get("committee_name")) or "")
    if key is None:
        return None, REFUSAL_COMMITTEE_NOT_LISTED
    listed = set().union(
        *(ids for (b, a, _), ids in index.items() if (b, a) == (biennium, chamber))
    )
    named = curated.get((biennium, chamber, key))
    found = ({named} & listed) if named is not None else index.get((biennium, chamber, key))
    if not found:
        return None, REFUSAL_COMMITTEE_NOT_LISTED
    if len(found) > 1:
        return None, REFUSAL_COMMITTEE_AMBIGUOUS
    return next(iter(found)), None


def member_for(
    row: dict[str, Any], index: MemberIndex, *, aliases: CommitteeMap
) -> tuple[str | None, str | None]:
    """``(member id, refusal)`` — exactly one of them. The surname must match whole; the
    first printed initial must open the member's first name wherever one is printed.
    ``aliases``: ``(biennium, chamber, folded surname) → MemberId``, curated."""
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
    alias = aliases.get((biennium, chamber, surname))
    if alias is not None and alias in members:
        found.add(alias)
    if not found:
        return None, REFUSAL_MEMBER_NOT_LISTED
    if len(found) > 1:
        return None, REFUSAL_NAME_AMBIGUOUS
    return next(iter(found)), None


def presiding_chair(row: dict[str, Any]) -> bool:
    """The printed chair of a committee its chamber's presiding officer chairs by rule."""
    chair = _text(row.get("officer_kind")) == _CHAIR_KIND
    key = name_key(_text(row.get("committee_name")) or "")
    return chair and (_text(row.get("chamber")), key) in PRESIDING_OFFICER_CHAIRS
