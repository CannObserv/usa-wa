"""The conformed committee-meeting tier (#67): staging ⨝ the org crosswalk."""

from datetime import date, datetime

from usa_wa_pipeline.conformed import meetings

ENTITY = "01KW9TXGD69XZN8BC57AJQWK0H"


def _ref(**over):
    row = {
        "biennium": "2025-26",
        "agenda_id": "32300",
        "committee_wsl_id": "31643",
        "committee_agency": "House",
        "committee_name": "Finance",
        "source": "usa_wa_legislature",
        "resource_id": "committee-meetings:2024-12-02:2026-12-06",
    }
    row.update(over)
    return row


def test_a_meeting_publishes_as_staged() -> None:
    staged = {
        "biennium": "2025-26",
        "agenda_id": "32300",
        "agency": "House",
        "committee_type": "Full Committee",
        "meeting_date": date(2026, 1, 14),
        "starts_at": datetime(2026, 1, 14, 21, 30),
        "cancelled": False,
        "revised_at": None,
        "room": "House Hearing Rm A",
        "building": None,
        "city": "Olympia",
        "state": "WA",
        "contact_information": None,
        "notes": None,
        "withdrawn": False,
        "last_listed_at": None,
        "withdrawn_seen_at": None,
        "wire_sha256": None,
        "source": "usa_wa_legislature",
        "resource_id": "committee-meetings:2024-12-02:2026-12-06",
    }
    [row] = meetings.meeting_rows([staged])
    assert row == staged
    assert list(row) == list(meetings.COMMITTEE_MEETING_SCHEMA)


def test_a_committee_resolves_through_the_org_crosswalk() -> None:
    [row] = meetings.meeting_committee_rows([_ref()], orgs={"usa_wa_legislature:31643": ENTITY})
    assert row["committee_entity_id"] == ENTITY
    assert row["committee_name"] == "Finance"
    assert list(row) == list(meetings.MEETING_COMMITTEE_SCHEMA)


def test_an_unregistered_committee_publishes_with_no_entity() -> None:
    """Named by the ``committee_meetings_committee_unregistered`` warn, never dropped."""
    [row] = meetings.meeting_committee_rows([_ref(committee_wsl_id="-9")], orgs={})
    assert (row["committee_wsl_id"], row["committee_entity_id"]) == ("-9", None)
