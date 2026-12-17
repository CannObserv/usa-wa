"""The conformed legislation tier (#28): staging + the registry → the five D1 datasets.

A version's identity is the registry's ``bill_version`` ULID, keyed
``usa_wa_legislature:<biennium>:<bill_id>`` (D5): WSL's opaque version id as served, never
parsed. A bill is structural, ``<namespace>:<biennium>:<number>``
(:func:`usa_wa_common.legislation.bill_key`), and is no registry entity: ``bills`` folds a
bill's published versions onto its current one.

Sponsors resolve through the person and org crosswalks, whose WSL id spaces are disjoint, so
the crosswalk that resolves an id is the sponsor's kind. A sponsor neither resolves is
published unresolved and counted, never dropped (a dbt ``warn`` names it).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import date
from typing import Any

import duckdb

from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.legislation.versions import (
    SPONSORLESS_TYPES,
    sponsor_list_versions,
)
from usa_wa_common.legislation import NAMESPACE_BILL, NAMESPACE_INITIATIVE
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA
from usa_wa_pipeline.staging.legislation import (
    COMPANION_SCHEMA,
    OBSERVATION_FIRST_SEEN,
    OBSERVATION_SETTLED,
)

#: The source a version's natural key is asserted under.
BILL_VERSION_SOURCE = WSL_SOURCE_SLUG

#: The source a sponsor's person or committee key is asserted under (the registrar's).
SPONSOR_SOURCE = WSL_SOURCE_SLUG

SPONSOR_KIND_PERSON = "person"
SPONSOR_KIND_COMMITTEE = "committee"

#: The closed vocabularies the datasets publish, each also a dbt ``accepted_values`` and a
#: ``FieldDoc`` enum (``test_each_enum_is_one_vocabulary_in_three_places``).
BILL_NAMESPACES = (NAMESPACE_BILL, NAMESPACE_INITIATIVE)
SPONSOR_OBSERVATIONS = (OBSERVATION_FIRST_SEEN, OBSERVATION_SETTLED)
SPONSOR_TYPES = ("primary", "secondary")
SPONSOR_KINDS = (SPONSOR_KIND_PERSON, SPONSOR_KIND_COMMITTEE)

BILL_SCHEMA = {
    "bill_key": "VARCHAR",
    "namespace": "VARCHAR",
    "biennium": "VARCHAR",
    "bill_number": "BIGINT",
    "legislation_type": "VARCHAR",
    "original_agency": "VARCHAR",
    "active": "BOOLEAN",
    "current_bill_id": "VARCHAR",
    "short_description": "VARCHAR",
    "long_description": "VARCHAR",
    "legal_title": "VARCHAR",
    "first_introduced_date": "DATE",
    **PROVENANCE_SCHEMA,
}
BILL_VERSION_SCHEMA = {
    "biennium": "VARCHAR",
    "bill_id": "VARCHAR",
    "entity_id": "VARCHAR",
    "bill_key": "VARCHAR",
    "bill_number": "BIGINT",
    "substitute_version": "BIGINT",
    "engrossed_version": "BIGINT",
    "legislation_type": "VARCHAR",
    "original_agency": "VARCHAR",
    "active": "BOOLEAN",
    "introduced_date": "DATE",
    "request": "VARCHAR",
    "state_fiscal_note": "BOOLEAN",
    "local_fiscal_note": "BOOLEAN",
    "appropriations": "BOOLEAN",
    "requested_by_governor": "BOOLEAN",
    "requested_by_budget_committee": "BOOLEAN",
    "requested_by_department": "BOOLEAN",
    "requested_by_other": "BOOLEAN",
    "short_description": "VARCHAR",
    "long_description": "VARCHAR",
    "legal_title": "VARCHAR",
    "current_status": "VARCHAR",
    "current_status_date": "DATE",
    "prime_sponsor_wsl_id": "VARCHAR",
    "prime_sponsor_entity_id": "VARCHAR",
    "sponsor_list_bill_id": "VARCHAR",
    "listed_only": "BOOLEAN",
    **PROVENANCE_SCHEMA,
}
BILL_SPONSORSHIP_SCHEMA = {
    "biennium": "VARCHAR",
    "bill_id": "VARCHAR",
    "observation": "VARCHAR",
    "observed_at": "VARCHAR",
    "sponsor_wsl_id": "VARCHAR",
    "sponsor_kind": "VARCHAR",
    "sponsor_entity_id": "VARCHAR",
    "sponsor_type": "VARCHAR",
    "rank": "BIGINT",
    **PROVENANCE_SCHEMA,
}
BILL_ACTION_SCHEMA = {
    "biennium": "VARCHAR",
    "bill_id": "VARCHAR",
    "action_date": "DATE",
    "ordinal": "BIGINT",
    "bill_key": "VARCHAR",
    "history_line": "VARCHAR",
    "status_code": "VARCHAR",
    "amended_by_opposite_body": "BOOLEAN",
    "partial_veto": "BOOLEAN",
    "veto": "BOOLEAN",
    "amendments_exist": "BOOLEAN",
    **PROVENANCE_SCHEMA,
}
#: A companion link, as staged: a link between versions, never a merge.
BILL_COMPANION_SCHEMA = dict(COMPANION_SCHEMA)

#: The staged version columns ``bill_versions`` publishes unchanged.
_VERSION_PASSTHROUGH = [
    column
    for column in BILL_VERSION_SCHEMA
    if column
    not in {
        "entity_id",
        "current_status",
        "current_status_date",
        "prime_sponsor_entity_id",
        "sponsor_list_bill_id",
    }
]


def bill_version_natural_key(biennium: str, bill_id: str) -> str:
    """A version's registry natural key (D5)."""
    return f"{BILL_VERSION_SOURCE}:{biennium}:{bill_id}"


def sponsor_natural_key(wsl_id: str) -> str:
    """A sponsor's person or committee natural key: the registrar's, for either kind."""
    return f"{SPONSOR_SOURCE}:{wsl_id}"


def records(relation: duckdb.DuckDBPyRelation) -> list[dict[str, Any]]:
    """A relation's rows as dicts of native values: ``None`` for a null, a ``date`` for a
    DATE, a ``bool`` for a BOOLEAN — never pandas' NaN or NaT."""
    columns = relation.columns
    return [dict(zip(columns, row, strict=True)) for row in relation.fetchall()]


def _version_key(row: dict[str, Any]) -> tuple[str, str]:
    return row["biennium"], row["bill_id"]


def _sponsor_lists(versions: list[dict[str, Any]]) -> dict[tuple[str, str], str]:
    """``(biennium, bill_id)`` → the version whose sponsor list it takes (#641 Q4), by the
    rule the harvest asks by (:func:`sponsor_list_versions`)."""
    by_biennium: dict[str, list[dict[str, Any]]] = {}
    for row in versions:
        by_biennium.setdefault(row["biennium"], []).append(
            {
                "Biennium": row["biennium"],
                "BillId": row["bill_id"],
                "BillNumber": row["bill_number"],
                "SubstituteVersion": row["substitute_version"],
                "EngrossedVersion": row["engrossed_version"],
                "ShortLegislationType": row["legislation_type"],
            }
        )
    lists = {}
    for biennium, rows in by_biennium.items():
        for bill_id, source in sponsor_list_versions(rows, biennium).items():
            lists[(biennium, bill_id)] = source
    return lists


def _newest_actions(actions: Iterable[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    newest: dict[tuple[str, str], dict[str, Any]] = {}
    for action in actions:
        key = _version_key(action)
        held = newest.get(key)
        if held is None or (action["action_date"], action["ordinal"]) > (
            held["action_date"],
            held["ordinal"],
        ):
            newest[key] = action
    return newest


def _current_status(
    version: dict[str, Any], action: dict[str, Any] | None
) -> tuple[str | None, date | None]:
    """The newest status: the status feed's latest action, else the version's own dated
    ``CurrentStatus`` if newer; never WSL's sentinel (staged as null)."""
    own = (version["status_code"], version["status_date"])
    if action is None:
        return own if own[1] is not None else (None, None)
    if own[1] is not None and own[1] > action["action_date"]:
        return own
    return action["status_code"], action["action_date"]


def bill_version_rows(
    versions: list[dict[str, Any]],
    actions: list[dict[str, Any]],
    *,
    bill_versions: dict[str, str],
    persons: dict[str, str],
) -> tuple[list[dict[str, Any]], Counter]:
    """Staged versions ⨝ the ``bill_version`` crosswalk → ``bill_versions`` rows.

    A version with no bill key (a refused type) or no registry entity is counted and left
    out: ``registry_coverage`` gates the second. ``prime_sponsor_entity_id`` resolves through
    the person crosswalk (the People, 5592, resolve nowhere); ``sponsor_list_bill_id`` names
    the version whose list this one takes, none for a sponsorless type."""
    counters: Counter = Counter()
    lists = _sponsor_lists(versions)
    newest = _newest_actions(actions)
    rows = []
    for version in sorted(versions, key=_version_key):
        if version["bill_key"] is None:
            counters["refused"] += 1
            continue
        entity_id = bill_versions.get(bill_version_natural_key(*_version_key(version)))
        if entity_id is None:
            counters["unregistered"] += 1
            continue
        status, status_date = _current_status(version, newest.get(_version_key(version)))
        prime = version["prime_sponsor_wsl_id"]
        prime_entity = persons.get(sponsor_natural_key(prime)) if prime else None
        if prime and prime_entity is None:
            counters["prime_sponsor_unresolved"] += 1
        sponsorless = version["legislation_type"] in SPONSORLESS_TYPES
        rows.append(
            {
                **{column: version[column] for column in _VERSION_PASSTHROUGH},
                "entity_id": entity_id,
                "current_status": status,
                "current_status_date": status_date,
                "prime_sponsor_entity_id": prime_entity,
                "sponsor_list_bill_id": None if sponsorless else lists[_version_key(version)],
            }
        )
        counters["published"] += 1
    return [{column: row[column] for column in BILL_VERSION_SCHEMA} for row in rows], counters


def _latest(version: dict[str, Any]) -> tuple[bool, bool, int, int, str]:
    """The version that describes a bill: an active one before an inactive, a detailed one
    before a listing, then the latest substitute and engrossing (old listings flag every
    version active)."""
    return (
        version["active"] is True,
        not version["listed_only"],
        version["substitute_version"] or 0,
        version["engrossed_version"] or 0,
        version["bill_id"],
    )


def bill_rows(bill_versions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Published versions → one ``bills`` row per bill key, folded onto the current one.

    ``current_bill_id`` is the latest active version, none when no version is active.
    ``original_agency`` is none where the versions disagree (an initiative filed in both
    chambers). ``first_introduced_date`` is the earliest real one."""
    by_bill: dict[str, list[dict[str, Any]]] = {}
    for version in bill_versions:
        by_bill.setdefault(version["bill_key"], []).append(version)
    rows = []
    for key in sorted(by_bill):
        members = by_bill[key]
        lead = max(members, key=_latest)
        agencies = {v["original_agency"] for v in members}
        introduced = [v["introduced_date"] for v in members if v["introduced_date"] is not None]
        rows.append(
            {
                "bill_key": key,
                "namespace": key.split(":", 1)[0],
                "biennium": lead["biennium"],
                "bill_number": lead["bill_number"],
                "legislation_type": lead["legislation_type"],
                "original_agency": agencies.pop() if len(agencies) == 1 else None,
                "active": any(v["active"] is True for v in members),
                "current_bill_id": lead["bill_id"] if lead["active"] is True else None,
                "short_description": lead["short_description"],
                "long_description": lead["long_description"],
                "legal_title": lead["legal_title"],
                "first_introduced_date": min(introduced) if introduced else None,
                "source": lead["source"],
                "resource_id": lead["resource_id"],
            }
        )
    return rows


def bill_sponsorship_rows(
    sponsors: list[dict[str, Any]], *, persons: dict[str, str], orgs: dict[str, str]
) -> tuple[list[dict[str, Any]], Counter]:
    """Staged sponsor observations → ``bill_sponsorships`` rows, each sponsor's kind the
    crosswalk that resolves its id. One neither resolves publishes with no kind and is
    counted."""
    counters: Counter = Counter()
    rows = []
    for sponsor in sponsors:
        key = sponsor_natural_key(sponsor["sponsor_wsl_id"])
        if key in persons:
            kind, entity_id = SPONSOR_KIND_PERSON, persons[key]
        elif key in orgs:
            kind, entity_id = SPONSOR_KIND_COMMITTEE, orgs[key]
        else:
            kind, entity_id = None, None
            counters["unresolved"] += 1
        counters[kind or "none"] += 1
        rows.append(
            {
                **{c: sponsor[c] for c in BILL_SPONSORSHIP_SCHEMA if c in sponsor},
                "sponsor_kind": kind,
                "sponsor_entity_id": entity_id,
            }
        )
    counters.setdefault("unresolved", 0)
    rows.sort(key=lambda r: (r["biennium"], r["bill_id"], r["observation"], r["rank"]))
    return [{c: row[c] for c in BILL_SPONSORSHIP_SCHEMA} for row in rows], counters


def bill_action_rows(
    actions: list[dict[str, Any]], versions: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Staged actions → ``bill_actions`` rows, each with its version's bill key: none for a
    version staging lacks, kept rather than dropped."""
    keys = {_version_key(v): v["bill_key"] for v in versions}
    return [
        {
            **{c: action[c] for c in BILL_ACTION_SCHEMA if c in action},
            "bill_key": keys.get(_version_key(action)),
        }
        for action in actions
    ]


def bill_companion_rows(companions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Staged companion links → ``bill_companions`` rows, unchanged."""
    return [{c: companion[c] for c in BILL_COMPANION_SCHEMA} for companion in companions]
