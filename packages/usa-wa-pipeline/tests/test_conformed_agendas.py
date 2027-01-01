"""The conformed agenda tier (#67): agendas, joined to their meetings and bills."""

import pytest

from usa_wa_pipeline.conformed import agendas

MEETINGS = [
    {"agenda_id": "1", "biennium": "2025-26"},
    {"agenda_id": "2", "biennium": "2027-28"},
    {"agenda_id": "3", "biennium": "1999-00"},
]
VERSION = {
    "biennium": "2025-26",
    "bill_id": "SHB 1234",
    "bill_key": "bill:2025-26:1234",
    "engrossed_version": 0,
    "entity_id": "01KW9TXGD69XZN8BC57AJQWK0H",
}


def _agenda(agenda_id="1", item_count=1):
    return {
        "agenda_id": agenda_id,
        "item_count": item_count,
        "unreadable": item_count is None,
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


def _agendas(*staged):
    return agendas.agenda_rows(staged, meetings=MEETINGS)


def _items(*staged, versions=(VERSION,)):
    return agendas.agenda_item_rows(staged, meetings=MEETINGS, versions=versions)


def _version(bill_id, substitute=0, engrossed=0, **over):
    return {
        "biennium": "2023-24",
        "bill_id": bill_id,
        "bill_key": "bill:2023-24:1508",
        "substitute_version": substitute,
        "engrossed_version": engrossed,
        "entity_id": f"ulid of {bill_id}",
    } | over


def _heard(bill_id, *versions):
    """What an item naming ``bill_id`` resolves to among ``versions``, as WSL lists a closed
    biennium's: ``(bill_key, bill_version_entity_id, bill_version_inferred)``."""
    [row] = _items(_item(item_biennium="2023-24", bill_id=bill_id), versions=versions)
    assert row["bill_id"] == bill_id
    return row["bill_key"], row["bill_version_entity_id"], row["bill_version_inferred"]


def test_an_agenda_takes_its_meetings_biennium() -> None:
    [row] = _agendas(_agenda(item_count=0))
    assert (row["biennium"], row["agenda_id"], row["item_count"]) == ("2025-26", "1", 0)
    assert list(row) == list(agendas.AGENDA_SCHEMA)


def test_an_upcoming_meetings_agenda_is_conformed_as_it_stands() -> None:
    """Published nightly at its latest version (owner, 2026-12-29), like the meeting itself."""
    staged = ["1", "2", "3"]
    assert [r["agenda_id"] for r in _agendas(*map(_agenda, staged))] == staged
    assert [r["biennium"] for r in _items(*map(_item, staged))] == ["2025-26", "2027-28", "1999-00"]


def test_an_agenda_of_a_meeting_we_do_not_hold_is_left_to_its_warning() -> None:
    assert _agendas(_agenda("99")) == [] and _items(_item("99")) == []


def test_an_agenda_never_read_is_not_published_as_an_empty_one() -> None:
    assert _agendas(_agenda(item_count=None)) == []
    assert "unreadable" not in agendas.AGENDA_SCHEMA


def test_a_bill_resolves_on_the_items_own_biennium() -> None:
    [row] = _items(_item())
    assert row["bill_key"] == "bill:2025-26:1234"
    assert row["bill_version_entity_id"] == VERSION["entity_id"]
    assert row["bill_version_inferred"] is False
    assert list(row) == list(agendas.AGENDA_ITEM_SCHEMA)
    [other] = _items(_item(item_biennium="2023-24"))
    assert (other["bill_id"], other["bill_key"]) == ("SHB 1234", None)


def test_an_item_with_no_bill_keeps_its_row() -> None:
    [row] = _items(_item(bill_id=None))
    assert row["bill_key"] is None and row["item_description"] == "Concerning housing."
    assert row["bill_version_inferred"] is None


#: HB 1508 as WSL lists it once its biennium closes: one row per substitute, under its last name.
FOLDED = (
    _version("HB 1508"),
    _version("2ESHB 1508", substitute=1, engrossed=2),
    _version("E2SHB 1508", substitute=2, engrossed=1),
)
NO_BILL = (None, None, None)


@pytest.mark.parametrize(
    ("heard", "listed"),
    [
        ("SHB 1508", "2ESHB 1508"),
        ("ESHB 1508", "2ESHB 1508"),
        ("2SHB 1508", "E2SHB 1508"),
    ],
)
def test_a_version_heard_before_it_was_engrossed_takes_the_engrossed_one(heard, listed) -> None:
    """#828: WSL renames a version when it is engrossed and, once the biennium closes, lists only
    the last name; the agenda keeps the one it was heard under."""
    assert _heard(heard, *FOLDED) == ("bill:2023-24:1508", f"ulid of {listed}", True)


def test_a_listed_version_is_never_inferred() -> None:
    """The current biennium lists every stage (2025-26's wires), so the item's own is there."""
    versions = (_version("EHB 1508", engrossed=1), _version("HB 1508"))
    assert _heard("HB 1508", *versions) == ("bill:2023-24:1508", "ulid of HB 1508", False)


def test_of_two_engrossings_the_first_after_the_hearing_is_taken() -> None:
    versions = (_version("2EHB 1508", engrossed=2), _version("EHB 1508", engrossed=1))
    assert _heard("HB 1508", *versions) == ("bill:2023-24:1508", "ulid of EHB 1508", True)


def test_a_version_no_engrossing_explains_stays_unmatched() -> None:
    """Another substitute's engrossing is not the item's: a real gap must still warn."""
    gap = (_version("HB 1508"), _version("E2SHB 1508", substitute=2, engrossed=1))
    assert _heard("SHB 1508", *gap) == NO_BILL
    assert _heard("HB 1508", _version("SHB 1508", substitute=1)) == NO_BILL
    assert _heard("SB 5999", *FOLDED) == NO_BILL


def test_an_engrossed_version_of_another_biennium_is_no_match() -> None:
    other = _version("EHB 1508", engrossed=1, biennium="2021-22", bill_key="bill:2021-22:1508")
    assert _heard("HB 1508", other) == NO_BILL
