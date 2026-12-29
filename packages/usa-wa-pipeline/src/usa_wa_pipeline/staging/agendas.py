"""Committee-meeting agenda staging (#67): each ``committee-meeting-items:<agenda id>``'s newest
answer → one row per agenda, and one per item.

An item has no id and its ``Order`` repeats within an agenda, so its key is its ``position``,
its 1-based place in the answer: only that sequence holds the outline (1, a, b, 2, a). An item's
``Biennium`` is half of its bill's key and need not be its meeting's, so it stages as
``item_biennium``; the meeting's joins downstream.

An agenda that answered with no items is a row with ``item_count`` 0, which is what tells it
from one not asked for yet. Earlier answers stay in the raw store, one entry a change.

**An answer that can't be read** is kept by the capture all the same, and must not stop the build,
which would hold back every dataset. The agenda stands as last read and is ``unreadable``, which
``stg_wsl_meeting_agendas_unreadable`` warns on; one never read has a null ``item_count``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature import parsing
from usa_wa_adapter_legislature.resources import (
    MEETING_ITEMS_RESOURCE_PREFIX,
    parse_meeting_items_resource_id,
)
from usa_wa_pipeline.staging.common import (
    PROVENANCE_SCHEMA,
    latest_wires,
    ok_fetches,
    provenance,
    text,
    trimmed,
)

logger = get_logger(__name__)

Parser = Callable[[bytes], list[dict[str, Any]]]

AGENDA_SCHEMA = {
    "agenda_id": "VARCHAR",
    "item_count": "BIGINT",
    "unreadable": "BOOLEAN",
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


@dataclass(frozen=True)
class _Answer:
    """One agenda's newest answer that could be read; ``items`` is ``None`` when none could."""

    resource_id: str
    agenda_id: str
    items: list[dict[str, Any]] | None
    unreadable: bool = False


def _last_read(store: RawStore, resource_id: str, parse: Parser) -> list[dict[str, Any]] | None:
    """The items of the newest answer under ``resource_id`` that parses, or ``None``."""
    for _, fetched, sha256 in reversed(ok_fetches(store, resource_id)):
        if fetched != resource_id:  # 3430 is a prefix of 34300
            continue
        try:
            return parse(store.object_path(sha256).read_bytes())
        except parsing.UnreadableWireError:
            continue
    return None


def _answers(store: RawStore, parse: Parser) -> Iterator[_Answer]:
    """Each agenda's newest answer, in resource-id order."""
    for resource_id, wire in latest_wires(store, MEETING_ITEMS_RESOURCE_PREFIX):
        agenda_id = text(parse_meeting_items_resource_id(resource_id))
        try:
            yield _Answer(resource_id, agenda_id, parse(wire))
        except parsing.UnreadableWireError as exc:
            logger.warning(
                "wsl_agenda_unreadable", extra={"resource_id": resource_id, "error": str(exc)}
            )
            items = _last_read(store, resource_id, parse)
            yield _Answer(resource_id, agenda_id, items, unreadable=True)


def agenda_rows(
    store: RawStore, *, parse: Parser = parsing.parse_committee_meeting_items
) -> list[dict[str, Any]]:
    """One row per agenda WSL has answered for."""
    return [
        {
            "agenda_id": answer.agenda_id,
            "item_count": None if answer.items is None else len(answer.items),
            "unreadable": answer.unreadable,
            **provenance(store, answer.resource_id),
        }
        for answer in _answers(store, parse)
    ]


def agenda_item_rows(
    store: RawStore, *, parse: Parser = parsing.parse_committee_meeting_items
) -> list[dict[str, Any]]:
    """One row per item, in the answer's order."""
    return [
        {
            "agenda_id": answer.agenda_id,
            "position": position,
            "hearing_type": trimmed(item.get("HearingType")),
            "hearing_type_description": trimmed(item.get("HearingTypeDescription")),
            "item_order": item.get("Order"),
            "sort_order": trimmed(item.get("SortOrderString")),
            "item_biennium": trimmed(item.get("Biennium")),
            "bill_id": trimmed(item.get("BillId")),
            "item_description": trimmed(item.get("ItemDescription")),
            **provenance(store, answer.resource_id),
        }
        for answer in _answers(store, parse)
        for position, item in enumerate(answer.items or [], start=1)
    ]
