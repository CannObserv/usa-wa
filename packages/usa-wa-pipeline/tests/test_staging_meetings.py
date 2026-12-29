"""Committee-meeting staging (#67): one row per ``AgendaId`` ever listed, across overlapping
windows and every archived wire, and one per (meeting, committee).

Parsers are injected; the offline SOAP parse is the adapter's contract, cassette-tested there.
"""

import json
from datetime import date, datetime
from typing import Any

import pytest

from clearinghouse_core.rawstore import RawStore
from usa_wa_pipeline.staging import meetings

CALENDAR = "committee-meetings:2025-01-01:2026-12-31"
FILING = "committee-meetings:2024-12-02:2026-12-06"
NEXT = "committee-meetings:2026-12-07:2028-12-03"
NULL_DATE = "0001-01-01T00:00:00"

HOUSING = {"Id": 34078, "Name": "Housing", "Agency": "Senate", "LongName": "Senate Housing"}
FINANCE = {"Id": 31643, "Name": "Finance", "Agency": "House", "LongName": "House Finance"}


def _meeting(agenda_id: int = 32300, **over: Any) -> dict[str, Any]:
    meeting = {
        "AgendaId": agenda_id,
        "Agency": "House",
        "Committees": {"Committee": [FINANCE]},
        "Room": "House Hearing Rm A and Virtual",
        "Building": "John L. O'Brien Building",
        "Address": "Olympia, WA",
        "City": "Olympia",
        "State": "WA",
        "ZipCode": 0,
        "Date": "2026-01-14T13:30:00",
        "Cancelled": False,
        "RevisedDate": NULL_DATE,
        "ContactInformation": None,
        "CommitteeType": "Full Committee",
        "Notes": "Possible other business.",
    }
    meeting.update(over)
    return meeting


def _wire(*listed: dict[str, Any]) -> bytes:
    return json.dumps(listed).encode()


def _parse(wire: bytes) -> list[dict[str, Any]]:
    """The meetings as zeep hands them: ``Date`` and ``RevisedDate`` naive datetimes."""
    listed = json.loads(wire) if wire else []
    for meeting in listed:
        for field in ("Date", "RevisedDate"):
            if meeting[field] is not None:
                meeting[field] = datetime.fromisoformat(meeting[field])
    return listed


def _ids(wire: bytes) -> frozenset[int]:
    return frozenset(meeting["AgendaId"] for meeting in _parse(wire))


def _store(tmp_path, *runs: tuple[str, dict[str, bytes]]) -> RawStore:
    """A store of ``(fetched_at, {resource_id: wire})`` runs, in order."""
    store = RawStore(tmp_path, "usa_wa_legislature")
    for when, resources in runs:
        run = store.open_run(run_id=when)
        for resource_id, body in resources.items():
            run.record(resource_id, body, url="u", fetched_at=datetime.fromisoformat(when))
        run.close()
    return store


def _one(tmp_path, *listed: dict[str, Any], resource: str = FILING) -> RawStore:
    return _store(tmp_path, ("2026-12-01T08:00:00+00:00", {resource: _wire(*listed)}))


def _meetings(store: RawStore) -> list[dict[str, Any]]:
    return meetings.committee_meeting_rows(store, parse=_parse, agenda_ids=_ids)


def _refs(store: RawStore) -> list[dict[str, Any]]:
    return meetings.meeting_committee_rows(store, parse=_parse, agenda_ids=_ids)


# --- stg_wsl_committee_meetings ----------------------------------------------------------


def test_a_meeting_stages_every_field_the_wire_carries(tmp_path) -> None:
    store = _one(
        tmp_path,
        _meeting(
            RevisedDate="2026-01-12T16:05:09.250000",
            ContactInformation="360-786-6140",
        ),
    )
    [row] = _meetings(store)
    assert row == {
        "biennium": "2025-26",
        "agenda_id": "32300",
        "agency": "House",
        "committee_type": "Full Committee",
        "meeting_date": date(2026, 1, 14),
        "starts_at": datetime(2026, 1, 14, 21, 30),
        "cancelled": False,
        "revised_at": datetime(2026, 1, 13, 0, 5, 9, 250000),
        "room": "House Hearing Rm A and Virtual",
        "building": "John L. O'Brien Building",
        "city": "Olympia",
        "state": "WA",
        "contact_information": "360-786-6140",
        "notes": "Possible other business.",
        "withdrawn": False,
        "last_listed_at": None,
        "withdrawn_seen_at": None,
        "wire_sha256": None,
        "source": "usa_wa_legislature",
        "resource_id": FILING,
    }
    assert list(row) == list(meetings.COMMITTEE_MEETING_SCHEMA)


def test_wsls_null_date_is_no_revision(tmp_path) -> None:
    """``0001-01-01`` on every meeting never revised, about a third of the archive."""
    [row] = _meetings(_one(tmp_path, _meeting()))
    assert row["revised_at"] is None


def test_the_time_is_pacific_summer_and_winter(tmp_path) -> None:
    """A 13:30 meeting is 13:30 in both seasons, so the wire's clock is Pacific's."""
    store = _one(
        tmp_path,
        _meeting(1, Date="2026-01-14T13:30:00"),
        _meeting(2, Date="2026-07-14T13:30:00"),
    )
    assert [r["starts_at"] for r in _meetings(store)] == [
        datetime(2026, 1, 14, 21, 30),
        datetime(2026, 7, 14, 20, 30),
    ]


def test_midnight_is_a_day_with_no_stated_time(tmp_path) -> None:
    """Agenda 31235: ``following adjournment of today's House floor session``."""
    [row] = _meetings(_one(tmp_path, _meeting(Date="2026-04-03T00:00:00")))
    assert (row["meeting_date"], row["starts_at"]) == (date(2026, 4, 3), None)


def test_an_evening_meeting_keeps_its_pacific_day(tmp_path) -> None:
    [row] = _meetings(_one(tmp_path, _meeting(Date="2026-01-14T18:00:00")))
    assert row["meeting_date"] == date(2026, 1, 14)
    assert row["starts_at"] == datetime(2026, 1, 15, 2, 0)


@pytest.mark.parametrize(
    ("resource", "biennium"), [(FILING, "2025-26"), (CALENDAR, "2025-26"), (NEXT, "2027-28")]
)
def test_an_undated_meeting_takes_its_windows_biennium(tmp_path, resource, biennium) -> None:
    """None in the archive; the sentinel is known on other WSL dates (#650). A window opens in
    December, so its label is the filing calendar's, not the biennium in session that day."""
    [row] = _meetings(_one(tmp_path, _meeting(Date=NULL_DATE), resource=resource))
    assert (row["biennium"], row["meeting_date"], row["starts_at"]) == (biennium, None, None)


@pytest.mark.parametrize("resource", [CALENDAR, NEXT])
def test_the_biennium_is_the_one_wsl_labels_a_meeting_with(tmp_path, resource) -> None:
    """WSL moves its label on the first day of session (owner, 2026-12-29): its agenda items say
    2025-26 on 2027-01-07 and 2027-28 on 2027-01-11, whatever window listed the meeting."""
    store = _one(
        tmp_path,
        _meeting(1, Date="2026-12-04T10:00:00"),
        _meeting(2, Date="2026-12-08T10:00:00"),
        _meeting(3, Date="2027-01-10T18:00:00"),
        _meeting(4, Date="2027-01-11T08:00:00"),
        resource=resource,
    )
    assert {r["agenda_id"]: r["biennium"] for r in _meetings(store)} == {
        "1": "2025-26",
        "2": "2025-26",
        "3": "2025-26",
        "4": "2027-28",
    }


def test_padding_and_blanks_are_not_values(tmp_path) -> None:
    """A virtual meeting serves a blank state (``'  '``); notes arrive padded."""
    store = _one(tmp_path, _meeting(City=None, State="  ", Building=None, Notes=" Virtual only "))
    [row] = _meetings(store)
    assert (row["city"], row["state"], row["building"]) == (None, None, None)
    assert row["notes"] == "Virtual only"


def test_a_meeting_two_windows_list_takes_the_newest_wires_copy(tmp_path) -> None:
    """Newest by fetch time, not by id: the calendar-year window sorts after the filing one."""
    store = _store(
        tmp_path,
        ("2026-11-24T08:00:00+00:00", {CALENDAR: _wire(_meeting(Cancelled=False))}),
        ("2026-12-06T08:00:00+00:00", {FILING: _wire(_meeting(Cancelled=True))}),
    )
    [row] = _meetings(store)
    assert (row["cancelled"], row["resource_id"]) == (True, FILING)


def test_a_rescheduled_meeting_moves_with_its_newest_wire(tmp_path) -> None:
    """Moved from one window's days into the next's: one row, on the new day."""
    store = _store(
        tmp_path,
        ("2026-12-06T08:00:00+00:00", {FILING: _wire(_meeting(Date="2026-12-04T10:00:00"))}),
        ("2026-12-08T08:00:00+00:00", {NEXT: _wire(_meeting(Date="2026-12-10T10:00:00"))}),
    )
    [row] = _meetings(store)
    assert (row["meeting_date"], row["resource_id"]) == (date(2026, 12, 10), NEXT)


def _status(row: dict[str, Any]) -> tuple[bool, datetime | None, datetime | None]:
    return row["withdrawn"], row["last_listed_at"], row["withdrawn_seen_at"]


def test_a_meeting_the_window_stops_listing_stays_withdrawn(tmp_path) -> None:
    """Agenda 33496 (owner, 2026-12-26): WSL took it down with no ``Cancelled`` copy. The
    public record keeps it as last listed, and says only that the listing ended."""
    old = _wire(_meeting(1), _meeting(2, Notes="As last listed"))
    store = _store(
        tmp_path,
        ("2026-06-30T06:04:00+00:00", {FILING: old}),
        ("2026-07-02T03:51:00+00:00", {FILING: old}),
        ("2026-07-08T06:04:00+00:00", {FILING: _wire(_meeting(1))}),
        ("2026-07-09T06:00:00+00:00", {FILING: _wire(_meeting(1, Room="B"))}),
    )
    listed, gone = _meetings(store)
    assert _status(listed) == (False, None, None)
    assert listed["wire_sha256"] is None
    assert _status(gone) == (
        True,
        datetime(2026, 7, 2, 3, 51),
        datetime(2026, 7, 8, 6, 4),
    )
    assert (gone["notes"], gone["cancelled"]) == ("As last listed", False)
    assert store.read_object(gone["wire_sha256"]) == old
    assert [r["agenda_id"] for r in _refs(store)] == ["1", "2"]


def test_a_newer_window_withdraws_what_a_frozen_one_still_lists(tmp_path) -> None:
    """The newest wire whose window covers a day is the authority for it."""
    store = _store(
        tmp_path,
        (
            "2026-11-24T08:00:00+00:00",
            {
                CALENDAR: _wire(
                    _meeting(1, Date="2026-12-09T10:00:00"),
                    _meeting(2, Date="2026-12-10T10:00:00"),
                    _meeting(3, Date="2026-01-14T10:00:00"),
                )
            },
        ),
        (
            "2026-12-08T08:00:00+00:00",
            {NEXT: _wire(_meeting(2, Date="2026-12-10T10:00:00"))},
        ),
    )
    assert {r["agenda_id"]: r["withdrawn"] for r in _meetings(store)} == {
        "1": True,
        "2": False,
        "3": False,
    }


def test_a_meeting_listed_again_is_not_withdrawn(tmp_path) -> None:
    store = _store(
        tmp_path,
        ("2026-07-01T08:00:00+00:00", {FILING: _wire(_meeting())}),
        ("2026-07-02T08:00:00+00:00", {FILING: _wire()}),
        ("2026-07-03T08:00:00+00:00", {FILING: _wire(_meeting())}),  # the first wire's bytes
    )
    [row] = _meetings(store)
    assert _status(row) == (False, None, None)


def test_a_withdrawal_keeps_its_first_sighting(tmp_path) -> None:
    """A withdrawn row holds still, so a quiet night mints no version."""
    store = _store(
        tmp_path,
        ("2026-07-01T08:00:00+00:00", {FILING: _wire(_meeting())}),
        ("2026-07-02T08:00:00+00:00", {FILING: _wire()}),
        ("2026-07-03T08:00:00+00:00", {FILING: _wire(_meeting(2))}),
    )
    assert _status(_meetings(store)[-1]) == (
        True,
        datetime(2026, 7, 1, 8),
        datetime(2026, 7, 2, 8),
    )


def test_an_archived_fault_withdraws_nothing(tmp_path) -> None:
    """No bytes is a benign fault (#82), not a window with no meetings."""
    store = _store(
        tmp_path,
        ("2026-07-01T08:00:00+00:00", {FILING: _wire(_meeting())}),
        ("2026-07-02T08:00:00+00:00", {FILING: b""}),
    )
    [row] = _meetings(store)
    assert row["withdrawn"] is False


def test_an_undated_meeting_is_withdrawn_by_its_own_window_only(tmp_path) -> None:
    undated = _wire(_meeting(Date=NULL_DATE))
    first = ("2026-07-01T08:00:00+00:00", {FILING: undated})
    other = _store(tmp_path / "a", first, ("2026-07-02T08:00:00+00:00", {CALENDAR: _wire()}))
    own = _store(tmp_path / "b", first, ("2026-07-02T08:00:00+00:00", {FILING: _wire()}))
    assert [r["withdrawn"] for r in _meetings(other)] == [False]
    assert [r["withdrawn"] for r in _meetings(own)] == [True]


def test_an_id_scan_that_disagrees_with_the_parse_is_refused(tmp_path) -> None:
    """A scan blind to WSL's element would read every meeting as withdrawn."""
    store = _one(tmp_path, _meeting())
    with pytest.raises(ValueError, match="AgendaId"):
        meetings.committee_meeting_rows(
            store, parse=_parse, agenda_ids=lambda wire: frozenset({32300, 1})
        )


def test_an_older_wire_withdraws_nothing(tmp_path) -> None:
    """A meeting added since the frozen window was last fetched (agenda 34330)."""
    store = _store(
        tmp_path,
        ("2026-11-24T08:00:00+00:00", {CALENDAR: _wire()}),
        ("2026-12-08T08:00:00+00:00", {NEXT: _wire(_meeting(Date="2026-12-09T15:00:00"))}),
    )
    assert len(_meetings(store)) == 1


def test_the_windows_last_day_is_covered_whole(tmp_path) -> None:
    store = _store(
        tmp_path,
        ("2026-11-24T08:00:00+00:00", {CALENDAR: _wire(_meeting(Date="2026-12-06T18:00:00"))}),
        ("2026-12-06T08:00:00+00:00", {FILING: _wire()}),
    )
    assert [r["withdrawn"] for r in _meetings(store)] == [True]


def test_an_empty_window_is_a_valid_wire(tmp_path) -> None:
    """A new filing window opens nearly empty, and an archived benign fault has no bytes."""
    store = _store(tmp_path, ("2026-12-07T08:00:00+00:00", {NEXT: _wire(), FILING: b""}))
    assert (_meetings(store), _refs(store)) == ([], [])


def test_meetings_are_ordered_by_agenda_number(tmp_path) -> None:
    store = _one(tmp_path, _meeting(10000), _meeting(9999))
    assert [r["agenda_id"] for r in _meetings(store)] == ["9999", "10000"]


# --- stg_wsl_committee_meeting_committees ------------------------------------------------


def test_a_joint_meeting_stages_one_row_per_committee(tmp_path) -> None:
    store = _one(tmp_path, _meeting(Agency="Senate", Committees={"Committee": [HOUSING, FINANCE]}))
    rows = _refs(store)
    assert rows == [
        {
            "biennium": "2025-26",
            "agenda_id": "32300",
            "committee_wsl_id": "31643",
            "committee_agency": "House",
            "committee_name": "Finance",
            "source": "usa_wa_legislature",
            "resource_id": FILING,
        },
        {
            "biennium": "2025-26",
            "agenda_id": "32300",
            "committee_wsl_id": "34078",
            "committee_agency": "Senate",
            "committee_name": "Housing",
            "source": "usa_wa_legislature",
            "resource_id": FILING,
        },
    ]
    assert list(rows[0]) == list(meetings.MEETING_COMMITTEE_SCHEMA)


def test_a_lone_committee_may_arrive_as_a_dict(tmp_path) -> None:
    [row] = _refs(_one(tmp_path, _meeting(Committees={"Committee": FINANCE})))
    assert row["committee_wsl_id"] == "31643"


def test_a_committee_listed_twice_is_one_row(tmp_path) -> None:
    store = _one(tmp_path, _meeting(Committees={"Committee": [FINANCE, FINANCE]}))
    assert len(_refs(store)) == 1


def test_a_meeting_naming_no_committee_keeps_its_row(tmp_path) -> None:
    """Published and named by a dbt warn, never dropped."""
    store = _one(tmp_path, _meeting(Committees=None))
    assert (len(_meetings(store)), _refs(store)) == (1, [])
