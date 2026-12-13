"""Caucus Committee-on-Committees proposals (#676) → one row per proposed officer per revision.

Every revision #647 archived is its own ``coc:<biennium>:<first-seen>:<sha12>:<document>``
resource, read whole by the adapter's pure reader
(:func:`~usa_wa_adapter_legislature.caucus.proposals.read_proposal`). Each row carries its
revision's caucus, chamber, biennium and first-seen day, so the conformed build
(``conformed.projected``) can order a caucus's revisions and tell which one stands.

**Names only:** the committee and the member are joined to ids in the conformed tier, as the
Journals' and directories' are. A document that reads no officer (a per-member announcement,
which prints prose) stages nothing: it is no revision of the proposal. A row whose title the
reader refused stages with ``refusal`` set, never dropped; so does a name printed twice under
one title on one committee (``listed_twice``), which would otherwise break the model's key.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import asdict
from typing import Any

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.caucus.coverage import Caucus
from usa_wa_adapter_legislature.caucus.proposals import (
    REFUSAL_LINE_UNPLACED,
    REFUSAL_TITLE_UNRECOGNIZED,
    ProposedOfficer,
    read_proposal,
)
from usa_wa_adapter_legislature.caucus.resources import (
    COC_RESOURCE_PREFIX,
    parse_coc_resource_id,
)
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA, latest_wires, provenance

REFUSAL_LISTED_TWICE = "listed_twice"
#: Every refusal a staged row can carry. dbt accepts exactly these.
REFUSALS = (REFUSAL_TITLE_UNRECOGNIZED, REFUSAL_LINE_UNPLACED, REFUSAL_LISTED_TWICE)

CAUCUS_OFFICER_SCHEMA = {
    "caucus": "VARCHAR",
    "chamber": "VARCHAR",
    "biennium": "VARCHAR",
    "seen_on": "DATE",
    "document": "VARCHAR",
    "committee_name": "VARCHAR",
    "printed_name": "VARCHAR",
    "honorific": "VARCHAR",
    "member_elect": "BOOLEAN",
    "first_name": "VARCHAR",
    "surname": "VARCHAR",
    "initials": "VARCHAR",
    "party": "VARCHAR",
    "city": "VARCHAR",
    "position": "VARCHAR",
    "officer_kind": "VARCHAR",
    "qualifier": "VARCHAR",
    "qualifier_slug": "VARCHAR",
    "membership_type": "VARCHAR",
    "refusal": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
CAUCUS_OFFICER_COLUMNS = list(CAUCUS_OFFICER_SCHEMA)

Reader = Callable[[bytes], list[ProposedOfficer]]


def _key(officer: ProposedOfficer) -> tuple[str, str, str | None, str | None]:
    """What one printed officer is once per revision: the committee, the name, the title."""
    title = officer.officer_kind or officer.position or officer.refusal
    return officer.committee_name, officer.printed_name, title, officer.qualifier_slug


def _revision_rows(
    caucus: Caucus, store: RawStore, resource_id: str, officers: list[ProposedOfficer]
) -> list[dict[str, Any]]:
    revision = parse_coc_resource_id(resource_id)
    doubled = {key for key, n in Counter(_key(o) for o in officers).items() if n > 1}
    rows = []
    for officer in officers:
        row = asdict(officer)
        if _key(officer) in doubled:
            row["refusal"] = REFUSAL_LISTED_TWICE
        rows.append(
            {
                **row,
                "caucus": caucus.code,
                "chamber": caucus.chamber,
                "biennium": revision.biennium,
                "seen_on": revision.seen_on,
                "document": revision.document,
                **provenance(store, resource_id),
            }
        )
    return [{column: row.get(column) for column in CAUCUS_OFFICER_COLUMNS} for row in rows]


def caucus_officer_rows(
    stores: Iterable[tuple[Caucus, RawStore]], *, read: Reader = read_proposal
) -> list[dict[str, Any]]:
    """Every caucus's held revisions → their officers: caucus by caucus in the order given,
    each caucus's revisions oldest first (first-seen day, then id), each in printed order."""
    rows: list[dict[str, Any]] = []
    for caucus, store in stores:
        revisions = sorted(
            latest_wires(store, COC_RESOURCE_PREFIX),
            key=lambda wire: (parse_coc_resource_id(wire[0]).seen_on, wire[0]),
        )
        for resource_id, wire in revisions:
            rows.extend(_revision_rows(caucus, store, resource_id, read(wire)))
    return rows
