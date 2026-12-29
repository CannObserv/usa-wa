"""The #302 parse seam: offline archived-wire parsers (#306).

Pinned here, databaselessly: an empty wire is the archived form of a benign fault (#82)
and parses to ``[]``; and a non-empty wire parses with the network **blocked** (#563) —
every ``parse_*`` builds its binding from the vendored WSDL, never a live ``?wsdl`` GET,
and returns exactly the records the live-WSDL binding parses from the same envelope.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from usa_wa_adapter_legislature import parsing
from usa_wa_adapter_legislature.parsing import (
    UnreadableWireError,
    parse_bill_sponsors,
    parse_committee_executive_actions,
    parse_committee_meeting_items,
    parse_committee_meetings,
    parse_committee_members,
    parse_committees,
    parse_legislation,
    parse_legislation_by_year,
    parse_legislation_introduced_since,
    parse_legislation_reported_out_of_committee,
    parse_legislation_types,
    parse_legislative_status_changes,
    parse_meeting_agenda_ids,
    parse_prefiled_legislation,
    parse_sponsors,
)
from usa_wa_adapter_legislature.transport import WSLClient

CASSETTE_DIR = Path(__file__).parent / "cassettes"

#: (parser, the live binding's parse of the same envelope, service, cassette): every
#: stored envelope a cassette holds for an operation the seam parses.
PARSE_CASES = [
    (
        parse_committees,
        WSLClient._parse_committees_sync,
        "CommitteeService",
        "committee_service_get_committees_2023-24.yaml",
    ),
    (
        parse_committee_members,
        WSLClient._parse_historical_committee_members_sync,
        "CommitteeService",
        "committee_service_get_committee_members_house_appropriations_2013-14.yaml",
    ),
    (
        parse_committee_members,
        WSLClient._parse_historical_committee_members_sync,
        "CommitteeService",
        "committee_service_get_committee_members_senate_ways_and_means_2013-14.yaml",
    ),
    (
        parse_sponsors,
        WSLClient._parse_sponsors_sync,
        "SponsorService",
        "sponsor_service_get_sponsors_2025-26.yaml",
    ),
    (
        parse_committee_meetings,
        WSLClient._parse_committee_meetings_sync,
        "CommitteeMeetingService",
        "committee_meeting_service_get_committee_meetings_2024-01-16.yaml",
    ),
    (
        parse_committee_executive_actions,
        WSLClient._parse_committee_executive_actions_sync,
        "CommitteeActionService",
        "committee_action_service_get_committee_executive_actions_by_bill_2025-26_5167.yaml",
    ),
    (
        parse_legislation_reported_out_of_committee,
        WSLClient._parse_legislation_reported_out_of_committee_sync,
        "CommitteeActionService",
        "committee_action_service_get_legislation_reported_out_of_committee_"
        "senate_ways_and_means_2025-03-24.yaml",
    ),
]


FIXTURES = Path(__file__).parent / "fixtures" / "legislation"

#: #28's ``LegislationService`` parsers: (parser, a stored wire's source, a field every row has).
#: The vendored binding is the live one (``test_transport_wsdl``'s one-fact test over the
#: ``…_types`` cassette), so these pin the seam's offline parse of real wires.
LEGISLATION_PARSERS = (
    parse_legislation_types,
    parse_legislation_by_year,
    parse_legislation,
    parse_legislation_introduced_since,
    parse_prefiled_legislation,
    parse_legislative_status_changes,
    parse_bill_sponsors,
)
LEGISLATION_CASES = [
    (
        parse_legislation_types,
        "cassette",
        "legislation_service_get_legislation_types.yaml",
        "ShortLegislationType",
    ),
    (parse_legislation_by_year, "fixture", "by_year_2025_sample.xml", "BillId"),
    (
        parse_legislation,
        "cassette",
        "legislation_service_get_legislation_2025-26_1217.yaml",
        "BillId",
    ),
    (
        parse_legislation_introduced_since,
        "fixture",
        "introduced_since_2025-01-01_sample.xml",
        "PrimeSponsorID",
    ),
    (
        parse_prefiled_legislation,
        "cassette",
        "legislation_service_get_prefiled_legislation_2026-12-16.yaml",
        "IntroducedDate",
    ),
    (
        parse_legislative_status_changes,
        "fixture",
        "status_2025-26_hb1217_sga9061.xml",
        "HistoryLine",
    ),
    (
        parse_bill_sponsors,
        "cassette",
        "legislation_service_get_sponsors_2025-26_2SSB_5186.yaml",
        "Order",
    ),
]


def _stored_envelope(cassette: str) -> bytes:
    """The recorded operation response — the wire the raw store archives."""
    interactions = yaml.safe_load((CASSETTE_DIR / cassette).read_text())["interactions"]
    [post] = [i for i in interactions if i["request"]["method"] == "POST"]
    return post["response"]["body"]["string"].encode()


@pytest.fixture
def cold_parse_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unload the seam's module-level clients, so the parse under test builds its binding
    from scratch — a binding an earlier test loaded must not mask a live WSDL GET."""
    for client in (
        parsing._committee_client,
        parsing._meeting_client,
        parsing._sponsor_client,
        parsing._action_client,
        parsing._legislation_client,
    ):
        monkeypatch.setattr(client, "_client", None)


def test_empty_wire_parses_to_empty_list_offline() -> None:
    assert parse_committees(b"") == []
    assert parse_committee_members(b"") == []
    assert parse_sponsors(b"") == []
    assert parse_committee_meetings(b"") == []
    assert parse_committee_executive_actions(b"") == []
    assert parse_legislation_reported_out_of_committee(b"") == []
    for parse in LEGISLATION_PARSERS:
        assert parse(b"") == []


@pytest.mark.parametrize(("parse", "live_parse", "service", "cassette"), PARSE_CASES)
def test_parses_stored_envelope_with_network_blocked(
    request: pytest.FixtureRequest,
    wsl_vcr: Any,
    parse: Callable[[bytes], list[dict[str, Any]]],
    live_parse: Callable[[WSLClient, bytes], list[dict[str, Any]]],
    service: str,
    cassette: str,
) -> None:
    wire = _stored_envelope(cassette)
    with wsl_vcr.use_cassette(cassette):
        # Today's records: the live-URL binding, its WSDL GET replayed from the cassette.
        expected = live_parse(WSLClient(service), wire)
    assert expected, "the envelope must carry rows, or equality proves nothing"

    request.getfixturevalue("cold_parse_clients")
    request.getfixturevalue("no_network")
    assert parse(wire) == expected


@pytest.mark.parametrize(("parse", "kind", "source", "field"), LEGISLATION_CASES)
def test_legislation_wires_parse_with_network_blocked(
    request: pytest.FixtureRequest,
    parse: Callable[[bytes], list[dict[str, Any]]],
    kind: str,
    source: str,
    field: str,
) -> None:
    wire = _stored_envelope(source) if kind == "cassette" else (FIXTURES / source).read_bytes()
    request.getfixturevalue("cold_parse_clients")
    request.getfixturevalue("no_network")
    rows = parse(wire)
    assert rows
    assert all(field in row for row in rows)


def test_agenda_ids_are_the_parsed_meetings_own() -> None:
    """#67: the cheap scan the staging replays every archived wire with."""
    wire = _stored_envelope("committee_meeting_service_get_committee_meetings_2024-01-16.yaml")
    ids = parse_meeting_agenda_ids(wire)
    assert ids == {meeting["AgendaId"] for meeting in parse_committee_meetings(wire)}
    assert ids


def test_an_agendas_items_parse_in_the_answers_order(cold_parse_clients, no_network) -> None:
    """#67. Not in the live-binding table: its cassette holds the operation alone, no WSDL."""
    wire = _stored_envelope("committee_meeting_service_get_committee_meeting_items_34300.yaml")
    items = parse_committee_meeting_items(wire)
    assert {item["AgendaId"] for item in items} == {34300}
    assert "".join(item["SortOrderString"] for item in items) == "1abcd2abc3abcd"


def test_a_cancelled_meetings_agenda_parses_to_nothing() -> None:
    """#67: an answer with no items is a result, as an archived benign fault's no bytes are."""
    wire = _stored_envelope(
        "committee_meeting_service_get_committee_meeting_items_34302_cancelled.yaml"
    )
    assert wire
    assert parse_committee_meeting_items(wire) == parse_committee_meeting_items(b"") == []


def test_an_agenda_answer_cut_short_is_unreadable_by_name(no_network) -> None:
    """#67: the capture keeps such an answer, so staging needs one error to catch."""
    wire = _stored_envelope("committee_meeting_service_get_committee_meeting_items_34300.yaml")
    with pytest.raises(UnreadableWireError):
        parse_committee_meeting_items(wire[: len(wire) // 2])


@pytest.mark.parametrize("body", ["", "<soap:Body/>"])
def test_an_envelope_that_answers_nothing_is_unreadable_by_name(body, no_network) -> None:
    """#67: zeep trips over a missing or an empty body rather than refusing it."""
    envelope = f'<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">{body}'
    with pytest.raises(UnreadableWireError):
        parse_committee_meeting_items(f"{envelope}</soap:Envelope>".encode())


def test_an_empty_wire_names_no_agenda() -> None:
    assert parse_meeting_agenda_ids(b"") == frozenset()
