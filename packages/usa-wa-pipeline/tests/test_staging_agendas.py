"""Committee-meeting agenda staging (#67): the newest answer per agenda, its items in order.

Parsers are injected; the offline SOAP parse is the adapter's contract, cassette-tested there.
"""

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.parsing import UnreadableWireError
from usa_wa_adapter_legislature.resources import meeting_items_resource_id
from usa_wa_pipeline.staging import agendas

#: An answer the capture kept that no binding reads.
TORN = b"<GetCommitteeMeetingItemsResponse><Commi"


def _item(**over: Any) -> dict[str, Any]:
    item = {
        "AgendaId": 32300,
        "HearingType": "Public",
        "HearingTypeDescription": "Public Hearing",
        "BillId": "SHB 1234",
        "ItemDescription": "Concerning housing.",
        "Order": 1,
        "Biennium": "2025-26",
        "SortOrderString": "1",
    }
    return item | over


@pytest.fixture
def store(tmp_path) -> RawStore:
    store = RawStore(tmp_path, "usa_wa_legislature")
    store.source_dir.mkdir(parents=True)
    return store


def _answer(store: RawStore, agenda_id: int, *items: dict[str, Any], **entry: Any) -> None:
    run = store.open_run()
    body = json.dumps(items).encode() if entry.get("status", "ok") == "ok" else None
    run.record(meeting_items_resource_id(agenda_id), body, url="u", **entry)
    run.close()


def _torn(store: RawStore, agenda_id: int, at: datetime) -> None:
    run = store.open_run()
    run.record(meeting_items_resource_id(agenda_id), TORN, url="u", fetched_at=at)
    run.close()


def _parse(wire: bytes) -> list[dict[str, Any]]:
    if wire == TORN:
        raise UnreadableWireError("torn")
    return json.loads(wire)


def _items(store):
    return agendas.agenda_item_rows(store, parse=_parse)


def _agendas(store):
    return agendas.agenda_rows(store, parse=_parse)


def test_an_item_is_staged_as_served(store) -> None:
    _answer(store, 32300, _item())
    [row] = _items(store)
    assert row == {
        "agenda_id": "32300",
        "position": 1,
        "hearing_type": "Public",
        "hearing_type_description": "Public Hearing",
        "item_order": 1,
        "sort_order": "1",
        "item_biennium": "2025-26",
        "bill_id": "SHB 1234",
        "item_description": "Concerning housing.",
        "source": "usa_wa_legislature",
        "resource_id": "committee-meeting-items:32300",
    }
    assert list(row) == list(agendas.AGENDA_ITEM_SCHEMA)


def test_position_is_the_place_in_the_answer_because_order_repeats(store) -> None:
    """Agenda 34300 runs 1, a, b, 2, a: ``Order`` restarts under each numbered item."""
    outline = [(1, "1"), (1, "a"), (2, "b"), (2, "2"), (1, "a")]
    _answer(store, 34300, *(_item(Order=o, SortOrderString=s) for o, s in outline))
    rows = _items(store)
    assert [row["position"] for row in rows] == [1, 2, 3, 4, 5]
    assert "".join(row["sort_order"] for row in rows) == "1ab2a"


def test_an_item_that_names_no_bill_has_a_null_one(store) -> None:
    _answer(store, 1, _item(BillId=None), _item(BillId="  "))
    assert [row["bill_id"] for row in _items(store)] == [None, None]


def test_the_newest_answer_stands_and_a_failed_ask_never_does(store) -> None:
    _answer(store, 1, _item(), _item(), fetched_at=datetime(2027, 1, 12, 20, 35, tzinfo=UTC))
    _answer(store, 1, _item(BillId="HB 9"), fetched_at=datetime(2027, 1, 12, 21, 35, tzinfo=UTC))
    _answer(store, 1, status="err", fetched_at=datetime(2027, 1, 12, 22, 35, tzinfo=UTC))
    assert [row["bill_id"] for row in _items(store)] == ["HB 9"]


def test_an_unreadable_answer_gives_way_to_the_newest_readable_one(store) -> None:
    """The capture keeps an answer no binding reads. Raising on it would stop every dataset's
    publish, so the agenda stands as last read, flagged for its warning."""
    _answer(store, 1, _item(BillId="HB 1"), fetched_at=datetime(2027, 1, 12, 19, 35, tzinfo=UTC))
    _answer(store, 1, _item(BillId="HB 2"), fetched_at=datetime(2027, 1, 12, 20, 35, tzinfo=UTC))
    _torn(store, 1, datetime(2027, 1, 12, 21, 35, tzinfo=UTC))
    _answer(store, 12, _item(), _item(), fetched_at=datetime(2027, 1, 12, 20, 50, tzinfo=UTC))
    assert [row["bill_id"] for row in _items(store) if row["agenda_id"] == "1"] == ["HB 2"]
    assert [(r["agenda_id"], r["item_count"], r["unreadable"]) for r in _agendas(store)] == [
        ("1", 1, True),
        ("12", 2, False),
    ]


def test_an_agenda_never_read_has_no_count_and_no_items(store) -> None:
    """Not 0, which says it listed nothing."""
    _torn(store, 1, datetime(2027, 1, 12, 21, 35, tzinfo=UTC))
    [row] = _agendas(store)
    assert (row["item_count"], row["unreadable"]) == (None, True)
    assert _items(store) == []


def test_an_empty_agenda_is_a_row_with_no_items(store) -> None:
    """What tells an agenda that listed nothing from one not asked for yet."""
    _answer(store, 1)
    _answer(store, 2, _item(), _item())
    assert _items(store)[0]["agenda_id"] == "2"
    assert [(row["agenda_id"], row["item_count"]) for row in _agendas(store)] == [
        ("1", 0),
        ("2", 2),
    ]
    assert list(_agendas(store)[0]) == list(agendas.AGENDA_SCHEMA)


def test_the_hourly_list_is_not_an_agenda(store) -> None:
    run = store.open_run()
    run.record("committee-meetings-upcoming:2027-28", b"[]", url="u")
    run.close()
    assert _agendas(store) == [] and _items(store) == []
