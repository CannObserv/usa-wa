"""The conformed amendments tier (#719): staging ⨝ ``bill_versions`` ⨝ the sponsor crosswalks.

An amendment's identity is structural, ``(year, name, floor_number, ordinal)`` (D1): no
registry kind. Each row carries its bill version through ``bill_versions`` on
``(biennium, bill_id)``, its chamber from the amendment document list (E1) or, with no document,
its floor's ``agency`` (they agree on all 29,212 floor rows that have both), and its sponsor.

The wire names a sponsor only by text (``SponsorName``), so the sponsor is matched (Q4), never
parsed: a floor row's (``agency`` set) against the members of that chamber that biennium, on
``last_name`` or ``<last_name>, <first initial>.``, the wire's form for a same-chamber namesake;
any other row's against the biennium's committees on ``name``, in the document's chamber when
the document list is held. One candidate resolves, several are ``ambiguous``, none is
``unmatched``, and no name is ``none``. A refusal is published and counted, never dropped.

**Elimination.** WSL writes same-chamber namesakes with an initial, except 2007-08's House,
which writes Brian Sullivan ``Sullivan, B.`` and Pat a bare ``Sullivan``. A bare last name that
several members answer to drops each member the biennium's rows already write with an initial
(an initialled form that names exactly one member); one left resolves (``sponsor_eliminated``).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

from usa_wa_pipeline.conformed.legislation import (
    SPONSOR_KIND_COMMITTEE,
    SPONSOR_KIND_PERSON,
    sponsor_natural_key,
)
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA
from usa_wa_pipeline.stubs import named

RESOLVED = "resolved"
AMBIGUOUS = "ambiguous"
UNMATCHED = "unmatched"
NO_SPONSOR = "none"

#: The closed vocabularies the dataset publishes, each also a dbt ``accepted_values`` and a
#: ``FieldDoc`` enum.
SPONSOR_RESOLUTIONS = (RESOLVED, AMBIGUOUS, UNMATCHED, NO_SPONSOR)

AMENDMENTS_SCHEMA = {
    "biennium": "VARCHAR",
    "year": "BIGINT",
    "name": "VARCHAR",
    "floor_number": "BIGINT",
    "ordinal": "BIGINT",
    "bill_id": "VARCHAR",
    "bill_number": "BIGINT",
    "bill_key": "VARCHAR",
    "bill_version_entity_id": "VARCHAR",
    "legislative_session": "VARCHAR",
    "amendment_type": "VARCHAR",
    "agency": "VARCHAR",
    "chamber": "VARCHAR",
    "sponsor_name": "VARCHAR",
    "sponsor_kind": "VARCHAR",
    "sponsor_wsl_id": "VARCHAR",
    "sponsor_entity_id": "VARCHAR",
    "sponsor_resolution": "VARCHAR",
    "description": "VARCHAR",
    "drafter": "VARCHAR",
    "floor_action": "VARCHAR",
    "floor_action_date": "TIMESTAMP",
    "document_exists": "BOOLEAN",
    "htm_url": "VARCHAR",
    "pdf_url": "VARCHAR",
    **PROVENANCE_SCHEMA,
}

Candidates = dict[tuple[str, str | None, str], set[str]]
Key = tuple[str, str | None, str]


def _member_forms(member: dict[str, Any]) -> list[str]:
    """The two names the wire may write a member by, both built from our own columns."""
    last, first = member.get("last_name"), member.get("first_name")
    if not last:
        return []
    forms = [last]
    if first:
        forms.append(f"{last}, {first[0]}.")
    return forms


def _member_index(members: Iterable[dict[str, Any]]) -> tuple[Candidates, set[Key]]:
    """``(biennium, agency, written name)`` → the member ids it may name, and the keys whose
    name is an initialled form (``Sullivan, B.``). A stub (#755) is no candidate."""
    index: Candidates = {}
    initialled: set[Key] = set()
    for member in named(members):
        for place, form in enumerate(_member_forms(member)):
            key = (member["biennium"], member["agency"], form)
            index.setdefault(key, set()).add(member["member_id"])
            if place:
                initialled.add(key)
    return index, initialled


def _written_with_an_initial(
    staged: Iterable[dict[str, Any]], members: Candidates, initialled: set[Key]
) -> set[Key]:
    """``(biennium, agency, member id)`` of each member some row names by an initialled form
    that answers to that member alone."""
    written: set[Key] = set()
    for amendment in staged:
        key = (amendment["biennium"], amendment["agency"], amendment["sponsor_name"])
        found = members.get(key, set())
        if key in initialled and len(found) == 1:
            written.add((key[0], key[1], next(iter(found))))
    return written


def _committee_index(committees: Iterable[dict[str, Any]]) -> Candidates:
    """``(biennium, chamber, name)`` and ``(biennium, None, name)`` → committee ids: the
    second answers a row whose chamber is not known."""
    index: Candidates = {}
    for row in committees:
        for chamber in (row["agency"], None):
            key = (row["biennium"], chamber, row["name"])
            index.setdefault(key, set()).add(row["committee_id"])
    return index


def _eliminate(found: set[str], key: Key, initialled: set[Key], written: set[Key]) -> set[str]:
    """A bare name's candidates less those the biennium writes with an initial."""
    if len(found) < 2 or key in initialled:
        return found
    return {m for m in found if (key[0], key[1], m) not in written}


def _match(
    amendment: dict[str, Any],
    chamber: str | None,
    members: tuple[Candidates, set[Key], set[Key]],
    committees: Candidates,
) -> tuple[str, str | None, str | None, bool]:
    """``(resolution, kind, wsl id, eliminated)`` for one amendment's ``SponsorName`` (Q4)."""
    name = amendment["sponsor_name"]
    if not name:
        return NO_SPONSOR, None, None, False
    eliminated = False
    if amendment["agency"]:
        kind = SPONSOR_KIND_PERSON
        index, initialled, written = members
        key = (amendment["biennium"], amendment["agency"], name)
        found = index.get(key, set())
        left = _eliminate(found, key, initialled, written)
        eliminated = len(found) > 1 and len(left) == 1
        found = left if eliminated else found
    else:
        kind = SPONSOR_KIND_COMMITTEE
        found = committees.get((amendment["biennium"], chamber, name), set())
    if len(found) == 1:
        return RESOLVED, kind, next(iter(found)), eliminated
    return (AMBIGUOUS if found else UNMATCHED), None, None, False


def amendment_rows(
    staged: list[dict[str, Any]],
    *,
    documents: list[dict[str, Any]],
    members: list[dict[str, Any]],
    committees: list[dict[str, Any]],
    versions: list[dict[str, Any]],
    persons: dict[str, str],
    orgs: dict[str, str],
) -> tuple[list[dict[str, Any]], Counter]:
    """Staged amendments → ``amendments`` rows, in staged (key) order.

    ``chamber`` is the document's, else the floor's ``agency``, else none. A bill no
    published version matches keeps its row with no bill key (``bill_unmatched``). A resolved
    sponsor the matching crosswalk lacks keeps its id with no entity (``sponsor_unregistered``):
    a dbt ``warn`` names it."""
    counters: Counter = Counter({r: 0 for r in SPONSOR_RESOLUTIONS} | {"sponsor_eliminated": 0})
    chambers = {(d["biennium"], d["name"]): d["chamber"] for d in documents}
    bills = {(v["biennium"], v["bill_id"]): v for v in versions}
    member_index, initialled = _member_index(members)
    written = _written_with_an_initial(staged, member_index, initialled)
    member_match = (member_index, initialled, written)
    committee_index = _committee_index(committees)
    crosswalks = {SPONSOR_KIND_PERSON: persons, SPONSOR_KIND_COMMITTEE: orgs}
    rows = []
    for amendment in staged:
        chamber = chambers.get((amendment["biennium"], amendment["name"])) or amendment["agency"]
        resolution, kind, wsl_id, eliminated = _match(
            amendment, chamber, member_match, committee_index
        )
        counters[resolution] += 1
        counters["sponsor_eliminated"] += eliminated
        entity_id = crosswalks[kind].get(sponsor_natural_key(wsl_id)) if kind else None
        if kind and entity_id is None:
            counters["sponsor_unregistered"] += 1
        bill = bills.get((amendment["biennium"], amendment["bill_id"]))
        if bill is None:
            counters["bill_unmatched"] += 1
        row = {
            **{c: amendment[c] for c in AMENDMENTS_SCHEMA if c in amendment},
            "bill_key": bill["bill_key"] if bill else None,
            "bill_version_entity_id": bill["entity_id"] if bill else None,
            "chamber": chamber,
            "sponsor_kind": kind,
            "sponsor_wsl_id": wsl_id,
            "sponsor_entity_id": entity_id,
            "sponsor_resolution": resolution,
        }
        rows.append({c: row[c] for c in AMENDMENTS_SCHEMA})
        counters["published"] += 1
    return rows, counters
