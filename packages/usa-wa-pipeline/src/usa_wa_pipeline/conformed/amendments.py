"""The conformed amendments tier (#719): staging ⨝ ``bill_versions`` ⨝ the sponsor crosswalks.

An amendment's identity is structural, ``(year, name, floor_number, ordinal)`` (D1): no
registry kind. Each row carries its bill version through ``bill_versions`` on
``(biennium, bill_id)``, its chamber from the amendment document list (E1), and its sponsor.

The wire names a sponsor only by text (``SponsorName``), so the sponsor is matched (Q4), never
parsed: a floor row's (``agency`` set) against the members of that chamber that biennium, on
``last_name`` or ``<last_name>, <first initial>.``, the wire's form for a same-chamber namesake;
any other row's against the biennium's committees on ``name``, in the document's chamber when
the document list is held. One candidate resolves, several are ``ambiguous``, none is
``unmatched``, and no name is ``none``. A refusal is published and counted, never dropped.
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


def _member_forms(member: dict[str, Any]) -> list[str]:
    """The two names the wire may write a member by, both built from our own columns."""
    last, first = member.get("last_name"), member.get("first_name")
    if not last:
        return []
    forms = [last]
    if first:
        forms.append(f"{last}, {first[0]}.")
    return forms


def _member_index(members: Iterable[dict[str, Any]]) -> Candidates:
    """``(biennium, agency, written name)`` → the member ids it may name."""
    index: Candidates = {}
    for member in members:
        for form in _member_forms(member):
            key = (member["biennium"], member["agency"], form)
            index.setdefault(key, set()).add(member["member_id"])
    return index


def _committee_index(committees: Iterable[dict[str, Any]]) -> Candidates:
    """``(biennium, chamber, name)`` and ``(biennium, None, name)`` → committee ids: the
    second answers a row whose chamber is not known."""
    index: Candidates = {}
    for row in committees:
        for chamber in (row["agency"], None):
            key = (row["biennium"], chamber, row["name"])
            index.setdefault(key, set()).add(row["committee_id"])
    return index


def _match(
    amendment: dict[str, Any],
    chamber: str | None,
    members: Candidates,
    committees: Candidates,
) -> tuple[str, str | None, str | None]:
    """``(resolution, kind, wsl id)`` for one amendment's ``SponsorName`` (Q4)."""
    name = amendment["sponsor_name"]
    if not name:
        return NO_SPONSOR, None, None
    if amendment["agency"]:
        kind = SPONSOR_KIND_PERSON
        found = members.get((amendment["biennium"], amendment["agency"], name), set())
    else:
        kind = SPONSOR_KIND_COMMITTEE
        found = committees.get((amendment["biennium"], chamber, name), set())
    if len(found) == 1:
        return RESOLVED, kind, next(iter(found))
    return (AMBIGUOUS if found else UNMATCHED), None, None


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

    ``chamber`` is the document's, none when the biennium's list is not held. A bill no
    published version matches keeps its row with no bill key (``bill_unmatched``). A resolved
    sponsor the matching crosswalk lacks keeps its id with no entity (``sponsor_unregistered``):
    a dbt ``warn`` names it."""
    counters: Counter = Counter({r: 0 for r in SPONSOR_RESOLUTIONS})
    chambers = {(d["biennium"], d["name"]): d["chamber"] for d in documents}
    bills = {(v["biennium"], v["bill_id"]): v for v in versions}
    member_index, committee_index = _member_index(members), _committee_index(committees)
    crosswalks = {SPONSOR_KIND_PERSON: persons, SPONSOR_KIND_COMMITTEE: orgs}
    rows = []
    for amendment in staged:
        chamber = chambers.get((amendment["biennium"], amendment["name"]))
        resolution, kind, wsl_id = _match(amendment, chamber, member_index, committee_index)
        counters[resolution] += 1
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
