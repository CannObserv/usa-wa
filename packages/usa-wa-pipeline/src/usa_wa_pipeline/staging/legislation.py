"""LegislationService staging row-builders (#28): raw wires → natural-key rows.

Five builders, one per staging model: the versions (``stg_wsl_legislation``), their companion
links, the action history (``stg_wsl_bill_actions``, the D2 ordinal), the per-version sponsor
observations, and the type list. Every hazard the #641 audit names (§ Recommendation 4) is
handled here, each pinned by a test: repeated version rows, WSL's ``0001-01-01`` null, the
loose status window, ``Order`` from 0 or 1, and an engrossed version's doubled sponsors.

``BillId`` is WSL's opaque version id and is never parsed; the biennium and bill id a wire
answers for come from its resource id, never from the id's text.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature import parsing
from usa_wa_adapter_legislature.legislation.versions import real_date, type_code
from usa_wa_adapter_legislature.resources import (
    BILL_SPONSORS_RESOURCE_PREFIX,
    BILL_SPONSORS_SETTLED_RESOURCE_PREFIX,
    LEGISLATION_LIST_RESOURCE_PREFIX,
    LEGISLATION_PREFILED_RESOURCE_PREFIX,
    LEGISLATION_RESOURCE_PREFIX,
    LEGISLATION_SINCE_RESOURCE_PREFIX,
    LEGISLATION_STATUS_RESOURCE_PREFIX,
    LEGISLATION_TYPES_RESOURCE_PREFIX,
    parse_legislation_status_resource_id,
)
from usa_wa_common.legislation import LEGISLATION_NAMESPACES, UnknownLegislationType, bill_key
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA, provenance, text

Parser = Callable[[bytes], list[dict[str, Any]]]

#: The version wires, each with its parse. The listing (``GetLegislationByYear``) carries only
#: :data:`LISTED_FIELDS`; the other three carry the whole ``Legislation`` row.
VERSION_PARSERS: dict[str, Parser] = {
    LEGISLATION_LIST_RESOURCE_PREFIX: parsing.parse_legislation_by_year,
    LEGISLATION_RESOURCE_PREFIX: parsing.parse_legislation,
    LEGISLATION_SINCE_RESOURCE_PREFIX: parsing.parse_legislation_introduced_since,
    LEGISLATION_PREFILED_RESOURCE_PREFIX: parsing.parse_prefiled_legislation,
}

#: What a ``LegislationInfo`` (the by-year listing) row carries.
LISTED_FIELDS = (
    "Biennium",
    "BillId",
    "BillNumber",
    "SubstituteVersion",
    "EngrossedVersion",
    "ShortLegislationType",
    "OriginalAgency",
    "Active",
    "DisplayNumber",
)

#: A version whose type code the namespace vocabulary does not know: keyed by nothing, staged.
REFUSAL_TYPE_UNKNOWN = "type_unknown"

OBSERVATION_FIRST_SEEN = "first_seen"
OBSERVATION_SETTLED = "settled"
_SPONSOR_OBSERVATIONS = {
    BILL_SPONSORS_RESOURCE_PREFIX: OBSERVATION_FIRST_SEEN,
    BILL_SPONSORS_SETTLED_RESOURCE_PREFIX: OBSERVATION_SETTLED,
}

LEGISLATION_SCHEMA = {
    "biennium": "VARCHAR",
    "bill_id": "VARCHAR",
    "bill_number": "BIGINT",
    "substitute_version": "BIGINT",
    "engrossed_version": "BIGINT",
    "legislation_type": "VARCHAR",
    "namespace": "VARCHAR",
    "bill_key": "VARCHAR",
    "refusal": "VARCHAR",
    "original_agency": "VARCHAR",
    "active": "BOOLEAN",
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
    "introduced_date": "DATE",
    "status_code": "VARCHAR",
    "status_history_line": "VARCHAR",
    "status_date": "DATE",
    "prime_sponsor_wsl_id": "VARCHAR",
    "listed_only": "BOOLEAN",
    "copies": "BIGINT",
    "conflicting": "BOOLEAN",
    **PROVENANCE_SCHEMA,
}
COMPANION_SCHEMA = {
    "biennium": "VARCHAR",
    "bill_id": "VARCHAR",
    "companion_biennium": "VARCHAR",
    "companion_bill_id": "VARCHAR",
    "companion_status": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
ACTION_SCHEMA = {
    "biennium": "VARCHAR",
    "bill_id": "VARCHAR",
    "action_date": "DATE",
    "ordinal": "BIGINT",
    "history_line": "VARCHAR",
    "status_code": "VARCHAR",
    "amended_by_opposite_body": "BOOLEAN",
    "partial_veto": "BOOLEAN",
    "veto": "BOOLEAN",
    "amendments_exist": "BOOLEAN",
    "in_window": "BOOLEAN",
    **PROVENANCE_SCHEMA,
}
BILL_SPONSOR_SCHEMA = {
    "biennium": "VARCHAR",
    "bill_id": "VARCHAR",
    "observation": "VARCHAR",
    "observed_at": "VARCHAR",
    "sponsor_wsl_id": "VARCHAR",
    "sponsor_type": "VARCHAR",
    "rank": "BIGINT",
    "name": "VARCHAR",
    "long_name": "VARCHAR",
    "agency": "VARCHAR",
    "acronym": "VARCHAR",
    "first_name": "VARCHAR",
    "last_name": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
LEGISLATION_TYPE_SCHEMA = {
    "legislation_type": "VARCHAR",
    "long_legislation_type": "VARCHAR",
    "namespace": "VARCHAR",
    **PROVENANCE_SCHEMA,
}


@dataclass(frozen=True)
class _Wire:
    resource_id: str
    fetched_at: str
    body: bytes


def _wires(store: RawStore, prefix: str) -> Iterator[_Wire]:
    """The newest ok wire per resource id under ``prefix``, with its fetch time, id-sorted."""
    for resource_id, entry in sorted(store.latest().items()):
        if resource_id.startswith(prefix):
            body = store.object_path(entry["sha256"]).read_bytes()
            yield _Wire(resource_id, entry["fetched_at"], body)


def _trim(value: Any) -> str | None:
    """A padded WSL code (``'Hsubst for     '``) as its text; blank is null."""
    return (str(value).strip() or None) if value is not None else None


def _day(value: datetime | date | None) -> date | None:
    return real_date(value)


# --- versions ----------------------------------------------------------------------------


@dataclass(frozen=True)
class _Copy:
    row: dict[str, Any]
    wire: _Wire
    full: bool
    served: int


def _q1_preference(copy: _Copy) -> tuple[bool, bool, bool, int]:
    """#641 Q1: among one wire's copies of a version, an active one, then one with a
    ``Request``, then one whose status is dated; the first served breaks a tie."""
    status = copy.row.get("CurrentStatus") or {}
    return (
        copy.row.get("Active") is True,
        bool(copy.row.get("Request")),
        _day(status.get("ActionDate")) is not None,
        -copy.served,
    )


def _chosen(parsers: Mapping[str, Parser], store: RawStore) -> list[tuple[_Copy, int, bool]]:
    """Each version's chosen copy, with its wire's copy count and whether they conflict.

    Within a wire the Q1 preference picks; across wires a full row outranks a listing, then
    the newest fetch wins (a version's ``Active`` moves as substitutes are made)."""
    per_wire: dict[tuple[str, str], dict[str, list[_Copy]]] = {}
    for prefix, parse in parsers.items():
        full = prefix != LEGISLATION_LIST_RESOURCE_PREFIX
        for wire in _wires(store, prefix):
            for served, row in enumerate(parse(wire.body)):
                key = (row["Biennium"], row["BillId"])
                copies = per_wire.setdefault(key, {}).setdefault(wire.resource_id, [])
                copies.append(_Copy(row, wire, full, served))
    chosen = []
    for key in sorted(per_wire):
        picks = []
        for copies in per_wire[key].values():
            pick = max(copies, key=_q1_preference)
            signatures = {(c.row.get("Active"), c.row.get("Request")) for c in copies}
            picks.append((pick, len(copies), len(signatures) > 1))
        chosen.append(
            max(picks, key=lambda p: (p[0].full, p[0].wire.fetched_at, p[0].wire.resource_id))
        )
    return chosen


def _keyed(row: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    """``(namespace, bill_key, refusal)`` for a version row."""
    code = type_code(row)
    try:
        key = bill_key(code, row["Biennium"], row["BillNumber"])
    except UnknownLegislationType:
        return None, None, REFUSAL_TYPE_UNKNOWN
    return LEGISLATION_NAMESPACES[code], key, None


def legislation_rows(
    store: RawStore, *, parsers: Mapping[str, Parser] = VERSION_PARSERS
) -> list[dict[str, Any]]:
    """The version wires → one row per version ``(biennium, bill_id)`` (#641 Q1, Q2).

    A row is attributed by its own ``Biennium`` (an ``IntroducedSince`` wire spans several).
    ``copies`` counts the chosen wire's rows for the version and ``conflicting`` says whether
    they disagree on ``Active`` or ``Request``: measured, never failed. WSL's ``0001-01-01``
    is null. A version known only from a listing stages ``listed_only`` with the listing's
    fields. A type the namespace vocabulary lacks stages with ``refusal`` and no key. A
    ``PrimeSponsorID`` of 0 (every appointment's) is no sponsor."""
    rows = []
    for copy, copies, conflicting in _chosen(parsers, store):
        row = copy.row
        status = row.get("CurrentStatus") or {}
        namespace, key, refusal = _keyed(row)
        rows.append(
            {
                "biennium": row["Biennium"],
                "bill_id": row["BillId"],
                "bill_number": row["BillNumber"],
                "substitute_version": row.get("SubstituteVersion"),
                "engrossed_version": row.get("EngrossedVersion"),
                "legislation_type": type_code(row),
                "namespace": namespace,
                "bill_key": key,
                "refusal": refusal,
                "original_agency": row.get("OriginalAgency"),
                "active": row.get("Active"),
                "request": row.get("Request"),
                "state_fiscal_note": row.get("StateFiscalNote"),
                "local_fiscal_note": row.get("LocalFiscalNote"),
                "appropriations": row.get("Appropriations"),
                "requested_by_governor": row.get("RequestedByGovernor"),
                "requested_by_budget_committee": row.get("RequestedByBudgetCommittee"),
                "requested_by_department": row.get("RequestedByDepartment"),
                "requested_by_other": row.get("RequestedByOther"),
                "short_description": row.get("ShortDescription"),
                "long_description": row.get("LongDescription"),
                "legal_title": row.get("LegalTitle"),
                "introduced_date": _day(row.get("IntroducedDate")),
                "status_code": _trim(status.get("Status")),
                "status_history_line": status.get("HistoryLine"),
                "status_date": _day(status.get("ActionDate")),
                "prime_sponsor_wsl_id": text(row.get("PrimeSponsorID") or None),
                "listed_only": not copy.full,
                "copies": copies,
                "conflicting": conflicting,
                **provenance(store, copy.wire.resource_id),
            }
        )
    return rows


def _companions(row: dict[str, Any]) -> list[dict[str, Any]]:
    """A version's ``Companions``: zeep hands a lone companion as a dict, not a list."""
    companions = (row.get("Companions") or {}).get("Companion") or []
    return [companions] if isinstance(companions, dict) else list(companions)


def companion_rows(
    store: RawStore, *, parsers: Mapping[str, Parser] = VERSION_PARSERS
) -> list[dict[str, Any]]:
    """Each chosen version copy's companion links: a link between versions, never a merge."""
    rows = []
    for copy, _, _ in _chosen(parsers, store):
        for companion in _companions(copy.row):
            rows.append(
                {
                    "biennium": copy.row["Biennium"],
                    "bill_id": copy.row["BillId"],
                    "companion_biennium": companion.get("Biennium"),
                    "companion_bill_id": companion.get("BillId"),
                    "companion_status": _trim(companion.get("Status")),
                    **provenance(store, copy.wire.resource_id),
                }
            )
    return rows


# --- actions (D2) ------------------------------------------------------------------------


@dataclass(frozen=True)
class _StatusWire:
    wire: _Wire
    begin: date
    end: date
    days: dict[date, list[dict[str, Any]]]

    def covers(self, day: date) -> bool:
        return self.begin <= day <= self.end

    @property
    def recency(self) -> tuple[str, str]:
        return self.wire.fetched_at, self.wire.resource_id


def _status_wires(store: RawStore, parse: Parser) -> dict[str, list[_StatusWire]]:
    by_biennium: dict[str, list[_StatusWire]] = {}
    for wire in _wires(store, LEGISLATION_STATUS_RESOURCE_PREFIX):
        biennium, begin, end = parse_legislation_status_resource_id(wire.resource_id)
        days: dict[date, list[dict[str, Any]]] = {}
        for row in parse(wire.body):
            day = _day(row.get("ActionDate"))
            if day is not None:
                days.setdefault(day, []).append(row)
        by_biennium.setdefault(biennium, []).append(_StatusWire(wire, begin, end, days))
    return by_biennium


def _authority(wires: list[_StatusWire], day: date) -> _StatusWire:
    """The wire a day's actions come from (D2): the newest whose window covers the day, else
    (WSL applies windows loosely, #641 Q5) the newest that returned rows for it."""
    covering = [w for w in wires if w.covers(day)]
    return max(covering or [w for w in wires if day in w.days], key=lambda w: w.recency)


def action_rows(
    store: RawStore, *, parse: Parser = parsing.parse_legislative_status_changes
) -> list[dict[str, Any]]:
    """``legislation-status:`` wires → one row per action, keyed ``(biennium, bill_id,
    action_date, ordinal)`` (D2).

    ``ordinal`` is the row's 1-based place among its version's rows that day in the one wire
    that is authoritative for the day, so a day's ordinals come from a single read and
    byte-identical repeats survive, told apart. The biennium is the request's, from the
    resource id. An action WSL dates ``0001-01-01`` has no day to key on and stages nothing."""
    rows = []
    for biennium, wires in sorted(_status_wires(store, parse).items()):
        for day in sorted({d for w in wires for d in w.days}):
            authority = _authority(wires, day)
            seen: dict[str, int] = {}
            for action in authority.days.get(day, []):
                bill_id = action["BillId"]
                seen[bill_id] = seen.get(bill_id, 0) + 1
                rows.append(
                    {
                        "biennium": biennium,
                        "bill_id": bill_id,
                        "action_date": day,
                        "ordinal": seen[bill_id],
                        "history_line": action.get("HistoryLine"),
                        "status_code": _trim(action.get("Status")),
                        "amended_by_opposite_body": action.get("AmendedByOppositeBody"),
                        "partial_veto": action.get("PartialVeto"),
                        "veto": action.get("Veto"),
                        "amendments_exist": action.get("AmendmentsExist"),
                        "in_window": authority.covers(day),
                        **provenance(store, authority.wire.resource_id),
                    }
                )
    rows.sort(key=lambda r: (r["biennium"], r["bill_id"], r["action_date"], r["ordinal"]))
    return rows


# --- sponsors ----------------------------------------------------------------------------


def _version_of(resource_id: str, prefix: str) -> tuple[str, str]:
    """``<prefix><biennium>:<bill id>`` → (biennium, bill id); the id is never parsed."""
    biennium, bill_id = resource_id.removeprefix(prefix).split(":", 1)
    return biennium, bill_id


def _ranked(sponsors: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
    """One version's list deduped on ``(Id, Type, Order)`` (an engrossed version's rows come
    twice, #641 Q4) and ranked by ``Order``, which starts at 0 or 1 by era: a rank, never an
    index. A row with no ``Order`` ranks after the rest, in served order."""
    unique: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
    for sponsor in sponsors:
        unique.setdefault((sponsor.get("Id"), sponsor.get("Type"), sponsor.get("Order")), sponsor)
    ordered = sorted(unique.values(), key=lambda s: (s.get("Order") is None, s.get("Order") or 0))
    return list(enumerate(ordered, start=1))


def bill_sponsor_rows(
    store: RawStore, *, parse: Parser = parsing.parse_bill_sponsors
) -> list[dict[str, Any]]:
    """``bill-sponsors:`` and ``bill-sponsors-settled:`` wires → one row per sponsor per
    observation (#641 Q4): ``first_seen`` on a version's first night, ``settled`` after WA's
    24-hour window. ``observed_at`` is the wire's fetch time. An empty list (an appointment)
    stages nothing."""
    rows = []
    for prefix, observation in _SPONSOR_OBSERVATIONS.items():
        for wire in _wires(store, prefix):
            biennium, bill_id = _version_of(wire.resource_id, prefix)
            for rank, sponsor in _ranked(parse(wire.body)):
                rows.append(
                    {
                        "biennium": biennium,
                        "bill_id": bill_id,
                        "observation": observation,
                        "observed_at": wire.fetched_at,
                        "sponsor_wsl_id": text(sponsor.get("Id")),
                        "sponsor_type": (sponsor.get("Type") or "").lower() or None,
                        "rank": rank,
                        "name": sponsor.get("Name"),
                        "long_name": sponsor.get("LongName"),
                        "agency": sponsor.get("Agency"),
                        "acronym": sponsor.get("Acronym"),
                        "first_name": sponsor.get("FirstName"),
                        "last_name": sponsor.get("LastName"),
                        **provenance(store, wire.resource_id),
                    }
                )
    rows.sort(key=lambda r: (r["biennium"], r["bill_id"], r["observation"], r["rank"]))
    return rows


# --- types -------------------------------------------------------------------------------


def legislation_type_rows(
    store: RawStore, *, parse: Parser = parsing.parse_legislation_types
) -> list[dict[str, Any]]:
    """``legislation-types:`` wires → one row per type code, with the namespace the
    vocabulary gives it (none for a code it lacks: a dbt test warns on that)."""
    types: dict[str, dict[str, Any]] = {}
    for wire in _wires(store, LEGISLATION_TYPES_RESOURCE_PREFIX):
        for row in parse(wire.body):
            code = row.get("ShortLegislationType")
            types[code] = {
                "legislation_type": code,
                "long_legislation_type": row.get("LongLegislationType"),
                "namespace": LEGISLATION_NAMESPACES.get(code or ""),
                **provenance(store, wire.resource_id),
            }
    return [types[code] for code in sorted(types, key=lambda c: c or "")]
