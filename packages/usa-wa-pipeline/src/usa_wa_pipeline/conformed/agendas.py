"""The conformed agenda tier (#67): staged agendas ⨝ their meetings ⨝ ``bill_versions``.

``committee_meeting_agendas`` has a row per agenda WSL answered for, ``committee_meeting_items``
a row per item; both take the meeting's biennium, their partition. An item's bill is a
lookup on its **own** ``(item_biennium, bill_id)``, never a parse of the id.

**Only meetings from before the current filing window** (owner, 2026-12-29: published as the
backfill acquires them). The window's own agendas change hourly and their changes are part of the
record: they join once the shape that shows a change is settled. The cut is the meeting's day, not
its label: from December to the first day of session those agendas are the old biennium's.
An agenda whose meeting ``committee_meetings`` does not hold has no biennium, so no row here:
``stg_wsl_meeting_agendas_meeting_unknown`` names it.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from usa_wa_common.legislative_calendar import filing_window
from usa_wa_pipeline.staging.agendas import AGENDA_ITEM_SCHEMA as STAGED_ITEM_SCHEMA
from usa_wa_pipeline.staging.agendas import AGENDA_SCHEMA as STAGED_AGENDA_SCHEMA
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA

AGENDA_SCHEMA = {"biennium": "VARCHAR", **STAGED_AGENDA_SCHEMA}
AGENDA_ITEM_SCHEMA = {
    "biennium": "VARCHAR",
    **{c: t for c, t in STAGED_ITEM_SCHEMA.items() if c not in PROVENANCE_SCHEMA},
    "bill_key": "VARCHAR",
    "bill_version_entity_id": "VARCHAR",
    **PROVENANCE_SCHEMA,
}


def _settled(meetings: Iterable[dict[str, Any]], filing: str) -> dict[str, str]:
    """Agenda id → biennium, for the meetings held before ``filing``'s window opened. An undated
    one goes by its label, which sorts by its four-digit start year."""
    opens, _ = filing_window(filing)
    return {
        m["agenda_id"]: m["biennium"]
        for m in meetings
        if (m["meeting_date"] < opens if m["meeting_date"] else m["biennium"] < filing)
    }


def agenda_rows(
    staged: Iterable[dict[str, Any]], *, meetings: Iterable[dict[str, Any]], filing: str
) -> list[dict[str, Any]]:
    """Staged agendas → ``committee_meeting_agendas`` rows, in staged order."""
    bienniums = _settled(meetings, filing)
    return [
        {"biennium": bienniums[agenda["agenda_id"]], **agenda}
        for agenda in staged
        if agenda["agenda_id"] in bienniums
    ]


def agenda_item_rows(
    staged: Iterable[dict[str, Any]],
    *,
    meetings: Iterable[dict[str, Any]],
    versions: Iterable[dict[str, Any]],
    filing: str,
) -> list[dict[str, Any]]:
    """Staged items → ``committee_meeting_items`` rows. A bill ``bill_versions`` lacks keeps its
    ``bill_id`` with no key; ``committee_meeting_items_bill_unmatched`` names it."""
    bienniums = _settled(meetings, filing)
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
