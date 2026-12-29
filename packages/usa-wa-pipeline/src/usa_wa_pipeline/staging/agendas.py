"""Committee-meeting agenda staging (#67): each ``committee-meeting-items:<agenda id>``'s newest
answer → one row per agenda, and one per item.

An item has no id and its ``Order`` repeats within an agenda, so its key is its ``position``,
its 1-based place in the answer: only that sequence holds the outline (1, a, b, 2, a). An item's
``Biennium`` is half of its bill's key and need not be its meeting's, so it stages as
``item_biennium``; the meeting's joins downstream.

An agenda that answered with no items is a row with ``item_count`` 0, which is what tells it
from one not asked for yet. Earlier answers stay in the raw store, one entry a change.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature import parsing
from usa_wa_adapter_legislature.resources import (
    MEETING_ITEMS_RESOURCE_PREFIX,
    parse_meeting_items_resource_id,
)
from usa_wa_pipeline.staging.common import (
    PROVENANCE_SCHEMA,
    latest_wires,
    provenance,
    text,
    trimmed,
)

Parser = Callable[[bytes], list[dict[str, Any]]]

AGENDA_SCHEMA = {
    "agenda_id": "VARCHAR",
    "item_count": "BIGINT",
    **PROVENANCE_SCHEMA,
}
AGENDA_ITEM_SCHEMA = {
    "agenda_id": "VARCHAR",
    "position": "BIGINT",
    "hearing_type": "VARCHAR",
    "hearing_type_description": "VARCHAR",
    "item_order": "BIGINT",
    "sort_order": "VARCHAR",
    "item_biennium": "VARCHAR",
    "bill_id": "VARCHAR",
    "item_description": "VARCHAR",
    **PROVENANCE_SCHEMA,
}


def _answers(store: RawStore, parse: Parser) -> Iterator[tuple[str, str, list[dict[str, Any]]]]:
    """``(resource id, agenda id, items)`` for each agenda's newest answer."""
    for resource_id, wire in latest_wires(store, MEETING_ITEMS_RESOURCE_PREFIX):
        yield resource_id, text(parse_meeting_items_resource_id(resource_id)), parse(wire)


def agenda_rows(
    store: RawStore, *, parse: Parser = parsing.parse_committee_meeting_items
) -> list[dict[str, Any]]:
    """One row per agenda WSL has answered for."""
    return [
        {"agenda_id": agenda_id, "item_count": len(items), **provenance(store, resource_id)}
        for resource_id, agenda_id, items in _answers(store, parse)
    ]


def agenda_item_rows(
    store: RawStore, *, parse: Parser = parsing.parse_committee_meeting_items
) -> list[dict[str, Any]]:
    """One row per item, in the answer's order."""
    return [
        {
            "agenda_id": agenda_id,
            "position": position,
            "hearing_type": trimmed(item.get("HearingType")),
            "hearing_type_description": trimmed(item.get("HearingTypeDescription")),
            "item_order": item.get("Order"),
            "sort_order": trimmed(item.get("SortOrderString")),
            "item_biennium": trimmed(item.get("Biennium")),
            "bill_id": trimmed(item.get("BillId")),
            "item_description": trimmed(item.get("ItemDescription")),
            **provenance(store, resource_id),
        }
        for resource_id, agenda_id, items in _answers(store, parse)
        for position, item in enumerate(items, start=1)
    ]
