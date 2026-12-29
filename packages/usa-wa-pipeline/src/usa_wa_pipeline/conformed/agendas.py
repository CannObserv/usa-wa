"""The conformed agenda tier (#67): staged agendas ⨝ their meetings ⨝ ``bill_versions``.

``committee_meeting_agendas`` has a row per agenda WSL answered for, ``committee_meeting_items``
a row per item; both take the meeting's biennium, their partition. An item's bill is a
lookup on its **own** ``(item_biennium, bill_id)``, never a parse of the id.

**Every agenda as it now stands** (owner, 2026-12-29), upcoming meetings' included: a night's
publish shows the newest answer, as ``committee_meetings`` does. The versions before it stay in the
raw store, every one, and are not in these rows (#815).
An agenda whose meeting ``committee_meetings`` does not hold has no biennium, so no row here:
``stg_wsl_meeting_agendas_meeting_unknown`` names it. Nor has one no answer of which could be
read: a row would say it listed nothing. ``stg_wsl_meeting_agendas_unreadable`` names it.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from usa_wa_pipeline.staging.agendas import AGENDA_ITEM_SCHEMA as STAGED_ITEM_SCHEMA
from usa_wa_pipeline.staging.agendas import AGENDA_SCHEMA as STAGED_AGENDA_SCHEMA
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA

AGENDA_SCHEMA = {
    "biennium": "VARCHAR",
    **{c: t for c, t in STAGED_AGENDA_SCHEMA.items() if c != "unreadable"},
}
AGENDA_ITEM_SCHEMA = {
    "biennium": "VARCHAR",
    **{c: t for c, t in STAGED_ITEM_SCHEMA.items() if c not in PROVENANCE_SCHEMA},
    "bill_key": "VARCHAR",
    "bill_version_entity_id": "VARCHAR",
    **PROVENANCE_SCHEMA,
}


def _bienniums(meetings: Iterable[dict[str, Any]]) -> dict[str, str]:
    """Agenda id → its meeting's biennium."""
    return {m["agenda_id"]: m["biennium"] for m in meetings}


def agenda_rows(
    staged: Iterable[dict[str, Any]], *, meetings: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Staged agendas → ``committee_meeting_agendas`` rows, in staged order."""
    bienniums = _bienniums(meetings)
    return [
        {
            column: bienniums[agenda["agenda_id"]] if column == "biennium" else agenda[column]
            for column in AGENDA_SCHEMA
        }
        for agenda in staged
        if agenda["agenda_id"] in bienniums and agenda["item_count"] is not None
    ]


def agenda_item_rows(
    staged: Iterable[dict[str, Any]],
    *,
    meetings: Iterable[dict[str, Any]],
    versions: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Staged items → ``committee_meeting_items`` rows. A bill ``bill_versions`` lacks keeps its
    ``bill_id`` with no key; ``committee_meeting_items_bill_unmatched`` names it."""
    bienniums = _bienniums(meetings)
    bills = {(v["biennium"], v["bill_id"]): v for v in versions}
    rows = []
    for item in staged:
        if item["agenda_id"] not in bienniums:
            continue
        bill = bills.get((item["item_biennium"], item["bill_id"]))
        row = {
            **item,
            "biennium": bienniums[item["agenda_id"]],
            "bill_key": bill["bill_key"] if bill else None,
            "bill_version_entity_id": bill["entity_id"] if bill else None,
        }
        rows.append({column: row[column] for column in AGENDA_ITEM_SCHEMA})
    return rows
