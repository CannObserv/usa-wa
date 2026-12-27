"""WSL staging rows (#306): archived SOAP wires → committees, sponsors,
committee members, meeting refs, committee officers (#650).

Each builder walks the raw store's ``latest.json`` (the newest ok wire per
resource — the file analog of the deleted cohort providers' "latest roster per
(biennium, committee)" rule), re-parses through the adapter's offline parse
seam (:mod:`usa_wa_adapter_legislature.parsing`, injectable for tests), and
emits plain dicts. Unknown upstream fields are read with ``.get`` — never key
a parser on an exact upstream string.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from clearinghouse_core.rawstore import RawStore
from clearinghouse_domain_legislative.membership_types import (
    MEMBERSHIP_ACTING,
    MEMBERSHIP_PRINCIPAL,
)
from usa_wa_adapter_legislature import parsing
from usa_wa_adapter_legislature.committee_actions.officers import (
    Title,
    UnrecognizedTitle,
    classify_position,
    signatures,
)
from usa_wa_adapter_legislature.meetings.windows import (
    COMMITTEE_MEETINGS_RESOURCE_PREFIX,
)
from usa_wa_adapter_legislature.member_rows import is_person
from usa_wa_adapter_legislature.resources import (
    COMMITTEE_EXEC_ACTIONS_RESOURCE_PREFIX,
    COMMITTEE_MEMBERS_HIST_RESOURCE_PREFIX,
    COMMITTEES_ROSTER_RESOURCE_PREFIX,
    SPONSORS_RESOURCE_PREFIX,
    parse_committee_exec_actions_resource_id,
    parse_committee_members_hist_resource_id,
)
from usa_wa_adapter_legislature.role_keys import qualifier_slug
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA, first_fetches
from usa_wa_pipeline.staging.common import latest_wires as _latest_wires
from usa_wa_pipeline.staging.common import provenance as _provenance
from usa_wa_pipeline.staging.common import text as _text

_MEETINGS_PREFIX = COMMITTEE_MEETINGS_RESOURCE_PREFIX

Parser = Callable[[bytes], list[dict[str, Any]]]

COMMITTEE_SCHEMA = {
    "biennium": "VARCHAR",
    "committee_id": "VARCHAR",
    "agency": "VARCHAR",
    "name": "VARCHAR",
    "long_name": "VARCHAR",
    "acronym": "VARCHAR",
    "phone": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
COMMITTEE_COLUMNS = list(COMMITTEE_SCHEMA)
SPONSOR_SCHEMA = {
    "biennium": "VARCHAR",
    "member_id": "VARCHAR",
    "agency": "VARCHAR",
    "name": "VARCHAR",
    "long_name": "VARCHAR",
    "first_name": "VARCHAR",
    "last_name": "VARCHAR",
    "party": "VARCHAR",
    "district": "VARCHAR",
    #: #755: a name-blanked stub (not ``is_person``), the wire's row for a superseded or
    #: departed (member, chamber) tenure. Kept as evidence (#364), flagged so no reader has to
    #: infer it from blank names.
    "stub": "BOOLEAN",
    **PROVENANCE_SCHEMA,
}
SPONSOR_COLUMNS = list(SPONSOR_SCHEMA)
COMMITTEE_MEMBER_SCHEMA = {
    "biennium": "VARCHAR",
    "committee_id": "VARCHAR",
    "committee_agency": "VARCHAR",
    "committee_name": "VARCHAR",
    "member_id": "VARCHAR",
    "name": "VARCHAR",
    "long_name": "VARCHAR",
    # The member's own identity fields, which the wire carries and the span tier
    # needs (#309): `is_person` screens name-blanked stubs on first+last name,
    # and `agency` is the member's chamber, distinct from `committee_agency`.
    "first_name": "VARCHAR",
    "last_name": "VARCHAR",
    "agency": "VARCHAR",
    "party": "VARCHAR",
    "district": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
COMMITTEE_MEMBER_COLUMNS = list(COMMITTEE_MEMBER_SCHEMA)
MEETING_SCHEMA = {
    "meeting_window": "VARCHAR",
    "meeting_agency": "VARCHAR",
    "committee_id": "VARCHAR",
    "committee_agency": "VARCHAR",
    "committee_name": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
MEETING_COLUMNS = list(MEETING_SCHEMA)
#: #600: when the ARCHIVE first held each member's listing for a biennium: ``fetched_at`` of
#: the earliest ok ``sponsors:<biennium>`` wire carrying them, and that wire's digest. Not when
#: WSL published it: for a biennium archived after the fact (all before 2027-28) it is just
#: the archive's start, so it is evidence only for one captured ahead of its term (#599).
FIRST_SEEN_SCHEMA = {
    "biennium": "VARCHAR",
    "member_id": "VARCHAR",
    "first_seen_at": "VARCHAR",
    "first_sha256": "VARCHAR",
    #: #755: no archived wire names the member that biennium, in either chamber: every
    #: sighting is a stub. A named sighting, when there is one, dates the row.
    "stub": "BOOLEAN",
    **PROVENANCE_SCHEMA,
}
FIRST_SEEN_COLUMNS = list(FIRST_SEEN_SCHEMA)
#: #650: one row per officer-biennium — every sighting of one (committee, member, title) in
#: a biennium's ``committee-exec-actions:`` wires, folded. ``officer_kind`` is the title's
#: span kind, null with ``refusal`` set when no title is recognized (never guessed, never
#: dropped) or the title is deliberately no officer; ``membership_type`` how it is held.
#: ``position``/``qualifier``/``name`` are the latest sighting's spelling; ``resource_id`` is
#: the first sighting's wire, ``last_resource_id`` the last's.
COMMITTEE_OFFICER_SCHEMA = {
    "biennium": "VARCHAR",
    "committee_id": "VARCHAR",
    "committee_agency": "VARCHAR",
    "committee_name": "VARCHAR",
    "member_id": "VARCHAR",
    "name": "VARCHAR",
    "position": "VARCHAR",
    "officer_kind": "VARCHAR",
    "qualifier": "VARCHAR",
    "qualifier_slug": "VARCHAR",
    "refusal": "VARCHAR",
    "membership_type": "VARCHAR",
    "first_sighted": "DATE",
    "last_sighted": "DATE",
    "signatures": "BIGINT",
    "last_resource_id": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
COMMITTEE_OFFICER_COLUMNS = list(COMMITTEE_OFFICER_SCHEMA)

#: Why a staged row builds no officer: a title nothing recognizes (a refusal), or one
#: deliberately no officer (a budget cabinet: excluded by decision, counted apart). The
#: cross-source refusals are the conformed tier's.
REFUSAL_TITLE_UNRECOGNIZED = "title_unrecognized"
REFUSAL_NOT_AN_OFFICER = "not_an_officer"


def committee_rows(
    store: RawStore, *, parse: Parser = parsing.parse_committees
) -> list[dict[str, Any]]:
    """``committees-roster:<biennium>`` wires → one row per (biennium, committee)."""
    rows = []
    for resource_id, wire in _latest_wires(store, COMMITTEES_ROSTER_RESOURCE_PREFIX):
        biennium = resource_id.removeprefix(COMMITTEES_ROSTER_RESOURCE_PREFIX)
        for record in parse(wire):
            rows.append(
                {
                    "biennium": biennium,
                    "committee_id": _text(record.get("Id")),
                    "agency": record.get("Agency"),
                    "name": record.get("Name"),
                    "long_name": record.get("LongName"),
                    "acronym": record.get("Acronym"),
                    "phone": record.get("Phone"),
                    **_provenance(store, resource_id),
                }
            )
    return rows


def sponsor_rows(
    store: RawStore, *, parse: Parser = parsing.parse_sponsors
) -> list[dict[str, Any]]:
    """``sponsors:<biennium>`` wires → one row per (biennium, member)."""
    rows = []
    for resource_id, wire in _latest_wires(store, SPONSORS_RESOURCE_PREFIX):
        biennium = resource_id.removeprefix(SPONSORS_RESOURCE_PREFIX)
        for record in parse(wire):
            rows.append(
                {
                    "biennium": biennium,
                    "member_id": _text(record.get("Id")),
                    "agency": record.get("Agency"),
                    "name": record.get("Name"),
                    "long_name": record.get("LongName"),
                    "first_name": record.get("FirstName"),
                    "last_name": record.get("LastName"),
                    "party": record.get("Party"),
                    "district": _text(record.get("District")),
                    "stub": not is_person(record),
                    **_provenance(store, resource_id),
                }
            )
    return rows


def committee_member_rows(
    store: RawStore, *, parse: Parser = parsing.parse_committee_members
) -> list[dict[str, Any]]:
    """``committee-members-hist:…`` wires → one row per (biennium, committee, member).

    The committee half of the key rides the resource id (#82); an empty wire is
    an archived benign fault (absent roster) and contributes nothing.
    """
    rows = []
    for resource_id, wire in _latest_wires(store, COMMITTEE_MEMBERS_HIST_RESOURCE_PREFIX):
        biennium, committee_id, agency, committee_name = parse_committee_members_hist_resource_id(
            resource_id
        )
        for record in parse(wire):
            rows.append(
                {
                    "biennium": biennium,
                    "committee_id": committee_id,
                    "committee_agency": agency,
                    "committee_name": committee_name,
                    "member_id": _text(record.get("Id")),
                    "name": record.get("Name"),
                    "long_name": record.get("LongName"),
                    "first_name": record.get("FirstName"),
                    "last_name": record.get("LastName"),
                    "agency": record.get("Agency"),
                    "party": record.get("Party"),
                    "district": _text(record.get("District")),
                    **_provenance(store, resource_id),
                }
            )
    return rows


def committee_refs(meeting: dict[str, Any]) -> list[dict[str, Any]]:
    """A meeting's nested ``Committees.Committee[]``: zeep renders a single child as a dict,
    several as a list, none as no block."""
    block = meeting.get("Committees") or {}
    refs = block.get("Committee") if isinstance(block, dict) else None
    if refs is None:
        return []
    return [refs] if isinstance(refs, dict) else list(refs)


def meeting_rows(
    store: RawStore, *, parse: Parser = parsing.parse_committee_meetings
) -> list[dict[str, Any]]:
    """``committee-meetings:<begin>:<end>`` wires → one row per (window, committee ref).

    All agencies kept: staging has no policy; the Joint/`Other` filter is a
    downstream concern. :mod:`usa_wa_pipeline.staging.meetings` stages the
    meetings themselves (#67).
    """
    rows = []
    for resource_id, wire in _latest_wires(store, _MEETINGS_PREFIX):
        window = resource_id.removeprefix(_MEETINGS_PREFIX)
        for meeting in parse(wire):
            for ref in committee_refs(meeting):
                rows.append(
                    {
                        "meeting_window": window,
                        "meeting_agency": meeting.get("Agency"),
                        "committee_id": _text(ref.get("Id")),
                        "committee_agency": ref.get("Agency"),
                        "committee_name": ref.get("Name"),
                        **_provenance(store, resource_id),
                    }
                )
    return rows


def first_seen_rows(
    store: RawStore, *, parse: Parser = parsing.parse_sponsors
) -> list[dict[str, Any]]:
    """Every ``sponsors:<biennium>`` wire ever archived → each member's first ARCHIVED listing
    (#600) — an upper bound on when WSL listed them, never a lower one.

    Staging reads only the newest wire per resource; a member-elect's start is evidenced
    by the earliest, so this walks every run manifest. The nightly refetches an unchanged
    wire and records it again, so each distinct digest is parsed once, at its earliest
    fetch.

    A name-blanked stub is no listing (#755): the first NAMED sighting dates the row, and a
    member no wire names that biennium keeps their first stub sighting, flagged ``stub``."""
    earliest = first_fetches(store, SPONSORS_RESOURCE_PREFIX)
    # (resource, member) → (at, sha), for any sighting and for named ones
    first: dict[tuple[str, str], tuple[str, str]] = {}
    named: dict[tuple[str, str], tuple[str, str]] = {}
    for (resource_id, sha), fetched_at in sorted(earliest.items()):
        wire = store.object_path(sha).read_bytes()
        for record in parse(wire):
            member = _text(record.get("Id"))
            if member is None:
                continue
            key = (resource_id, member)
            for seen in (first, named) if is_person(record) else (first,):
                if key not in seen or fetched_at < seen[key][0]:
                    seen[key] = (fetched_at, sha)
    rows = []
    for (resource_id, member), sighting in sorted(first.items()):
        fetched_at, sha = named.get((resource_id, member), sighting)
        rows.append(
            {
                "biennium": resource_id.removeprefix(SPONSORS_RESOURCE_PREFIX),
                "member_id": member,
                "first_seen_at": fetched_at,
                "first_sha256": sha,
                "stub": (resource_id, member) not in named,
                **_provenance(store, resource_id),
            }
        )
    return rows


@dataclass
class _Sighting:
    """One signature under a title, with what orders it: its day, then its wire."""

    day: date | None
    resource_id: str
    signature: dict[str, Any]
    committee: dict[str, Any]
    title: Title | None = None


#: WSL renders a missing ``DateTime`` as ``0001-01-01`` (#650: Senate Ways & Means, 2009-10);
#: any day before this is that null, not a date.
_HEARING_FLOOR = date(1900, 1, 1)


def _hearing_day(value: Any) -> date | None:
    """A ``HearingDate`` as a day: zeep hands a ``datetime``, a fixture may hand text. WSL's
    null sentinel (year 1) is no date."""
    if value is None:
        return None
    if isinstance(value, datetime):
        day = value.date()
    elif isinstance(value, date):
        day = value
    else:
        day = datetime.fromisoformat(str(value)).date()
    return day if day >= _HEARING_FLOOR else None


def _title_key(position: str | None) -> tuple[Title | None, str | None, str | None]:
    """``(title, qualifier_slug, refusal)`` — the title ``None`` with a refusal for a row that
    builds no officer, and all ``None`` for a plain member, who stages nothing. A refused or
    excluded row keys on its own text, spacing collapsed, in the slug's place."""
    try:
        title = classify_position(position)
    except UnrecognizedTitle:
        return None, " ".join((position or "").split()), REFUSAL_TITLE_UNRECOGNIZED
    if title.excluded:
        return None, " ".join((position or "").split()), REFUSAL_NOT_AN_OFFICER
    if title.kind is None:
        return None, None, None
    return title, (qualifier_slug(title.qualifier) if title.qualifier else None), None


def committee_officer_rows(
    store: RawStore, *, parse: Parser = parsing.parse_committee_executive_actions
) -> list[dict[str, Any]]:
    """``committee-exec-actions:<biennium>:<bill>`` wires → one row per officer-biennium (#650).

    Each action's ``Committee`` names the committee and each signature its member (by WSL
    ``MemberId``), so no name is matched. A title is read by its words
    (:func:`~usa_wa_adapter_legislature.committee_actions.officers.classify_position`); one
    nothing recognizes stages with ``refusal`` ``title_unrecognized``, one deliberately no
    officer (a budget cabinet) with ``not_an_officer``. ``membership_type`` is ``acting`` only
    where every sighting says so: a member who signed as Acting Chair and as Chair held the
    chair. Sightings are observations: a row says the title was signed under between
    ``first_sighted`` and ``last_sighted``, never when it was conferred. The biennium is the
    request's, from the resource id."""
    groups: dict[tuple[str, str, str, str | None, str | None], list[_Sighting]] = {}
    reasons: dict[tuple[str, str, str, str | None, str | None], str] = {}
    for resource_id, wire in _latest_wires(store, COMMITTEE_EXEC_ACTIONS_RESOURCE_PREFIX):
        biennium, _ = parse_committee_exec_actions_resource_id(resource_id)
        for action in parse(wire):
            committee = action.get("Committee") or {}
            day = _hearing_day(action.get("HearingDate"))
            for signature in signatures(action):
                title, slug, refusal = _title_key(signature.get("Position"))
                if title is None and refusal is None:
                    continue
                key = (
                    biennium,
                    _text(committee.get("Id")) or "",
                    _text(signature.get("MemberId")) or "",
                    title.kind if title else None,
                    slug,
                )
                if refusal:
                    reasons[key] = refusal
                groups.setdefault(key, []).append(
                    _Sighting(day, resource_id, signature, committee, title)
                )
    rows = []
    for key in sorted(groups, key=lambda k: tuple(part or "" for part in k)):
        biennium, committee_id, member_id, kind, slug = key
        seen = sorted(groups[key], key=lambda s: (s.day or date.min, s.resource_id))
        dated = [s for s in seen if s.day is not None]
        first = min(seen, key=lambda s: (s.day or date.max, s.resource_id))
        last = seen[-1]
        acting = all(
            s.title is not None and s.title.membership_type == MEMBERSHIP_ACTING for s in seen
        )
        rows.append(
            {
                "biennium": biennium,
                "committee_id": committee_id,
                "committee_agency": last.committee.get("Agency"),
                "committee_name": last.committee.get("Name"),
                "member_id": member_id,
                "name": last.signature.get("Name"),
                "position": last.signature.get("Position"),
                "officer_kind": kind,
                "qualifier": last.title.qualifier if last.title else None,
                "qualifier_slug": None if key in reasons else slug,
                "refusal": reasons.get(key),
                "membership_type": None
                if key in reasons
                else (MEMBERSHIP_ACTING if acting else MEMBERSHIP_PRINCIPAL),
                "first_sighted": dated[0].day if dated else None,
                "last_sighted": dated[-1].day if dated else None,
                "signatures": len(seen),
                "last_resource_id": last.resource_id,
                **_provenance(store, first.resource_id),
            }
        )
    return rows
