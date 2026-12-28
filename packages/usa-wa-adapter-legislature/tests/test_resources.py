"""The WSL archive's resource ids (#412): builders and parsers round-trip.

The two #649 ``CommitteeActionService`` keys lead with the biennium and end on the request's
own arguments, so epic #642's legislation build can read the same wires by (biennium, bill)
rather than fetch them again (the **For #641** note on CannObserv/usa-wa#641).
"""

from datetime import date

import pytest

from clearinghouse_core.rawstore import RESEARCH_RESOURCE_PREFIX
from usa_wa_adapter_legislature.meetings.windows import COMMITTEE_MEETINGS_RESOURCE_PREFIX
from usa_wa_adapter_legislature.resources import (
    AMENDMENT_DOCUMENTS_RESOURCE_PREFIX,
    AMENDMENTS_RESOURCE_PREFIX,
    BILL_SPONSORS_RESOURCE_PREFIX,
    BILL_SPONSORS_SETTLED_RESOURCE_PREFIX,
    COMMITTEE_EXEC_ACTIONS_RESOURCE_PREFIX,
    COMMITTEE_MEMBERS_HIST_RESOURCE_PREFIX,
    COMMITTEE_REPORTED_RESOURCE_PREFIX,
    COMMITTEES_RESOURCE_PREFIX,
    COMMITTEES_ROSTER_RESOURCE_PREFIX,
    LEGISLATION_LIST_RESOURCE_PREFIX,
    LEGISLATION_PREFILED_RESOURCE_PREFIX,
    LEGISLATION_RESOURCE_PREFIX,
    LEGISLATION_SINCE_RESOURCE_PREFIX,
    LEGISLATION_STATUS_RESOURCE_PREFIX,
    LEGISLATION_TYPES_RESOURCE_PREFIX,
    MEETING_ITEMS_RESOURCE_PREFIX,
    SPONSORS_RESOURCE_PREFIX,
    UPCOMING_MEETINGS_RESOURCE_PREFIX,
    amendment_documents_resource_id,
    amendments_resource_id,
    bill_documents_resource_id,
    bill_sponsors_resource_id,
    bill_sponsors_settled_resource_id,
    committee_exec_actions_resource_id,
    committee_reported_resource_id,
    legislation_list_resource_id,
    legislation_prefiled_resource_id,
    legislation_resource_id,
    legislation_since_resource_id,
    legislation_status_resource_id,
    legislation_types_resource_id,
    meeting_items_resource_id,
    parse_amendment_documents_resource_id,
    parse_amendments_resource_id,
    parse_bill_documents_resource_id,
    parse_bill_sponsors_resource_id,
    parse_committee_exec_actions_resource_id,
    parse_committee_reported_resource_id,
    parse_legislation_list_resource_id,
    parse_legislation_resource_id,
    parse_legislation_since_resource_id,
    parse_legislation_status_resource_id,
    parse_meeting_items_resource_id,
    upcoming_meetings_resource_id,
)


def test_exec_actions_id_is_biennium_then_bill() -> None:
    rid = committee_exec_actions_resource_id("2025-26", 5167)
    assert rid == "committee-exec-actions:2025-26:5167"
    assert parse_committee_exec_actions_resource_id(rid) == ("2025-26", 5167)


def test_reported_id_names_the_window_and_the_committee() -> None:
    rid = committee_reported_resource_id(
        "2025-26", date(2025, 1, 13), date(2026, 12, 31), "456", "Senate", "Ways & Means"
    )
    assert rid == "committee-reported:2025-26:2025-01-13:2026-12-31:456:Senate:Ways & Means"
    assert parse_committee_reported_resource_id(rid) == (
        "2025-26",
        date(2025, 1, 13),
        date(2026, 12, 31),
        "456",
        "Senate",
        "Ways & Means",
    )


def test_a_colon_in_a_committee_name_round_trips() -> None:
    rid = committee_reported_resource_id(
        "2003-04", date(2003, 1, 13), date(2004, 12, 31), "1", "House", "A: B"
    )
    assert parse_committee_reported_resource_id(rid)[-1] == "A: B"


@pytest.mark.parametrize(
    "parse", [parse_committee_exec_actions_resource_id, parse_committee_reported_resource_id]
)
def test_a_foreign_id_is_refused(parse) -> None:
    with pytest.raises(ValueError):
        parse("committees-roster:2025-26")


def test_no_prefix_is_a_prefix_of_another() -> None:
    """Staging selects wires by ``startswith`` (``staging.common``): a new prefix that began
    with an old one would leak its wires into that model, and change a published dataset."""
    prefixes = [
        COMMITTEES_RESOURCE_PREFIX,
        COMMITTEES_ROSTER_RESOURCE_PREFIX,
        SPONSORS_RESOURCE_PREFIX,
        COMMITTEE_MEMBERS_HIST_RESOURCE_PREFIX,
        COMMITTEE_MEETINGS_RESOURCE_PREFIX,
        COMMITTEE_EXEC_ACTIONS_RESOURCE_PREFIX,
        COMMITTEE_REPORTED_RESOURCE_PREFIX,
        # #728: imported research recordings share this slug and must stay out of every model.
        RESEARCH_RESOURCE_PREFIX,
        # #28: the legislation harvest. None may start with ``sponsors`` (the member roster).
        LEGISLATION_TYPES_RESOURCE_PREFIX,
        LEGISLATION_LIST_RESOURCE_PREFIX,
        LEGISLATION_RESOURCE_PREFIX,
        LEGISLATION_SINCE_RESOURCE_PREFIX,
        LEGISLATION_PREFILED_RESOURCE_PREFIX,
        LEGISLATION_STATUS_RESOURCE_PREFIX,
        BILL_SPONSORS_RESOURCE_PREFIX,
        BILL_SPONSORS_SETTLED_RESOURCE_PREFIX,
        # #719: amendments, and the amendment document list.
        AMENDMENTS_RESOURCE_PREFIX,
        AMENDMENT_DOCUMENTS_RESOURCE_PREFIX,
        # #67: the hourly agendas, and the hourly list, which must not reach the meetings model.
        MEETING_ITEMS_RESOURCE_PREFIX,
        UPCOMING_MEETINGS_RESOURCE_PREFIX,
    ]
    for a in prefixes:
        for b in prefixes:
            assert a == b or not b.startswith(a), (a, b)


def test_legislation_ids_name_the_request() -> None:
    """#28: each id is the request's own arguments, so a resumed run knows what it holds."""
    assert legislation_types_resource_id("2027-28") == "legislation-types:2027-28"
    assert legislation_list_resource_id(2025) == "legislation-list:2025"
    assert parse_legislation_list_resource_id("legislation-list:2025") == 2025
    assert legislation_resource_id("2023-24", 2109) == "legislation:2023-24:2109"
    assert parse_legislation_resource_id("legislation:2023-24:2109") == ("2023-24", 2109)
    assert legislation_since_resource_id(date(2025, 1, 1)) == "legislation-since:2025-01-01"
    assert parse_legislation_since_resource_id("legislation-since:2025-01-01") == date(2025, 1, 1)
    assert legislation_prefiled_resource_id("2027-28") == "legislation-prefiled:2027-28"
    rid = legislation_status_resource_id("2025-26", date(2025, 1, 1), date(2026, 12, 31))
    assert rid == "legislation-status:2025-26:2025-01-01:2026-12-31"
    assert parse_legislation_status_resource_id(rid) == (
        "2025-26",
        date(2025, 1, 1),
        date(2026, 12, 31),
    )


def test_a_versions_two_sponsor_asks_are_two_ids() -> None:
    """#28 C4: the first-seen and settled lists are kept apart by id, never by fetch time,
    so an identical settled list is not collapsed into the first one."""
    first = bill_sponsors_resource_id("2025-26", "2SSB 5186")
    settled = bill_sponsors_settled_resource_id("2025-26", "2SSB 5186")
    assert first == "bill-sponsors:2025-26:2SSB 5186"
    assert settled == "bill-sponsors-settled:2025-26:2SSB 5186"
    assert parse_bill_sponsors_resource_id(first) == ("2025-26", "2SSB 5186")
    assert parse_bill_sponsors_resource_id(settled) == ("2025-26", "2SSB 5186")


@pytest.mark.parametrize(
    "parse",
    [
        parse_legislation_resource_id,
        parse_legislation_list_resource_id,
        parse_legislation_since_resource_id,
        parse_legislation_status_resource_id,
        parse_bill_sponsors_resource_id,
    ],
)
def test_a_foreign_legislation_id_is_refused(parse) -> None:
    with pytest.raises(ValueError):
        parse("sponsors:2025-26")


def test_an_amendment_year_round_trips() -> None:
    assert amendments_resource_id(2027) == "amendments:2027"
    assert parse_amendments_resource_id("amendments:2027") == 2027


def test_an_amendment_document_list_round_trips() -> None:
    assert amendment_documents_resource_id("2025-26") == "amendment-documents:2025-26"
    assert parse_amendment_documents_resource_id("amendment-documents:2025-26") == "2025-26"


def test_a_bill_document_list_round_trips() -> None:
    assert bill_documents_resource_id("2027-28") == "bill-documents:2027-28"
    assert parse_bill_documents_resource_id("bill-documents:2027-28") == "2027-28"


@pytest.mark.parametrize(
    "parse",
    [
        parse_amendments_resource_id,
        parse_amendment_documents_resource_id,
        parse_bill_documents_resource_id,
    ],
)
def test_an_amendment_parse_refuses_a_foreign_id(parse) -> None:
    with pytest.raises(ValueError):
        parse("legislation-list:2025")


def test_meeting_ids_name_the_agenda_and_the_biennium() -> None:
    """#67: an ``AgendaId`` is WSL's own and unique over every biennium, so it is the key."""
    assert meeting_items_resource_id(34300) == "committee-meeting-items:34300"
    assert parse_meeting_items_resource_id("committee-meeting-items:34300") == 34300
    assert upcoming_meetings_resource_id("2027-28") == "committee-meetings-upcoming:2027-28"
    with pytest.raises(ValueError):
        parse_meeting_items_resource_id("committee-meetings:2027-01-01:2027-01-02")
