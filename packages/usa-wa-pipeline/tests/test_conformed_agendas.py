"""The conformed agenda tier (#67): settled agendas, joined to their meetings and bills."""

from datetime import date

from usa_wa_pipeline.conformed import agendas

MEETINGS = [
    {"agenda_id": "1", "biennium": "2025-26", "meeting_date": date(2026, 12, 4)},
    {"agenda_id": "2", "biennium": "2027-28", "meeting_date": date(2027, 1, 11)},
    {"agenda_id": "3", "biennium": "1999-00", "meeting_date": date(1999, 2, 1)},
    {"agenda_id": "4", "biennium": "2025-26", "meeting_date": date(2026, 12, 8)},
    {"agenda_id": "5", "biennium": "2025-26", "meeting_date": None},
    {"agenda_id": "6", "biennium": "2027-28", "meeting_date": None},
]
VERSION = {
    "biennium": "2025-26",
    "bill_id": "SHB 1234",
    "bill_key": "bill:2025-26:1234",
    "entity_id": "01KW9TXGD69XZN8BC57AJQWK0H",
}


def _agenda(agenda_id="1", item_count=1):
    return {
        "agenda_id": agenda_id,
        "item_count": item_count,
        "source": "usa_wa_legislature",
        "resource_id": f"committee-meeting-items:{agenda_id}",
    }


def _item(agenda_id="1", **over):
    return {
        "agenda_id": agenda_id,
        "position": 1,
        "hearing_type": "Public",
        "hearing_type_description": "Public Hearing",
        "item_order": 1,
        "sort_order": "1",
        "item_biennium": "2025-26",
        "bill_id": "SHB 1234",
        "item_description": "Concerning housing.",
        "source": "usa_wa_legislature",
        "resource_id": f"committee-meeting-items:{agenda_id}",
    } | over


def _agendas(*staged, filing="2027-28"):
    return agendas.agenda_rows(staged, meetings=MEETINGS, filing=filing)


def _items(*staged, filing="2027-28"):
    return agendas.agenda_item_rows(staged, meetings=MEETINGS, versions=[VERSION], filing=filing)


def test_an_agenda_takes_its_meetings_biennium() -> None:
    [row] = _agendas(_agenda(item_count=0))
    assert (row["biennium"], row["agenda_id"], row["item_count"]) == ("2025-26", "1", 0)
    assert list(row) == list(agendas.AGENDA_SCHEMA)


def test_only_agendas_from_before_the_filing_window_are_conformed() -> None:
    """The current window's agendas still change: they join once their changes have a shape.
    The cut is the meeting's day, not its label: December's meetings are 2025-26 until the
    session opens, and change hourly all the same."""
    staged = [_agenda(str(i)) for i in range(1, 7)]
    assert [r["agenda_id"] for r in _agendas(*staged)] == ["1", "3", "5"]
    assert [r["agenda_id"] for r in _items(*(_item(str(i)) for i in range(1, 7)))] == [
        "1",
        "3",
        "5",
    ]
    assert len(_agendas(*staged, filing="2029-30")) == 6


def test_an_agenda_of_a_meeting_we_do_not_hold_is_left_to_its_warning() -> None:
    assert _agendas(_agenda("99")) == [] and _items(_item("99")) == []


def test_a_bill_resolves_on_the_items_own_biennium() -> None:
    [row] = _items(_item())
    assert row["bill_key"] == "bill:2025-26:1234"
    assert row["bill_version_entity_id"] == VERSION["entity_id"]
    assert list(row) == list(agendas.AGENDA_ITEM_SCHEMA)
    [other] = _items(_item(item_biennium="2023-24"))
    assert (other["bill_id"], other["bill_key"]) == ("SHB 1234", None)


def test_an_item_with_no_bill_keeps_its_row() -> None:
    [row] = _items(_item(bill_id=None))
    assert row["bill_key"] is None and row["item_description"] == "Concerning housing."
