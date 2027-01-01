"""The conformed agenda tier (#67): staged agendas ⨝ their meetings ⨝ ``bill_versions``.

``committee_meeting_agendas`` has a row per agenda WSL answered for, ``committee_meeting_items``
a row per item; both take the meeting's biennium, their partition. An item's bill is a
lookup on its **own** ``(item_biennium, bill_id)``, never a parse of the id.

**A version can be listed under a later name than the one heard (#828).** Engrossing renames it,
and once a biennium closes WSL lists only its last name: an item heard as ``SB 5175`` takes
``ESB 5175``, marked ``bill_version_inferred``. ``bill_id`` stays as the agenda gave it.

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

from usa_wa_adapter_legislature.legislation.versions import names_before_engrossing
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
    "bill_version_inferred": "BOOLEAN",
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


def _renamed(versions: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """``(biennium, earlier name)`` → the version engrossing renamed: the next one, of several."""
    renamed: dict[tuple[str, str], dict[str, Any]] = {}
    for version in sorted(versions, key=lambda v: v["engrossed_version"] or 0):
        for name in names_before_engrossing(version["bill_id"], version["engrossed_version"]):
            renamed.setdefault((version["biennium"], name), version)
    return renamed


def agenda_item_rows(
    staged: Iterable[dict[str, Any]],
    *,
    meetings: Iterable[dict[str, Any]],
    versions: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Staged items → ``committee_meeting_items`` rows. A version ``bill_versions`` lists under a
    later name is ``bill_version_inferred``. One it lacks altogether keeps its ``bill_id`` with no
    key; ``committee_meeting_items_bill_unmatched`` names it."""
    bienniums = _bienniums(meetings)
    versions = list(versions)
    listed = {(v["biennium"], v["bill_id"]): v for v in versions}
    renamed = _renamed(versions)
    rows = []
    for item in staged:
        if item["agenda_id"] not in bienniums:
            continue
        named = (item["item_biennium"], item["bill_id"])
        bill = listed.get(named) or renamed.get(named)
        row = {
            **item,
            "biennium": bienniums[item["agenda_id"]],
            "bill_key": bill["bill_key"] if bill else None,
            "bill_version_entity_id": bill["entity_id"] if bill else None,
            "bill_version_inferred": named not in listed if bill else None,
        }
        rows.append({column: row[column] for column in AGENDA_ITEM_SCHEMA})
    return rows
