"""``GetCommitteeMeetingItems`` transport (#67): one agenda's items, the wire kept.

Cassettes are two of the audit's own recordings (``docs/research/cassettes/67``), reused. They
hold the operation alone: the client binds to the vendored WSDL, so no ``?wsdl`` is asked for.
"""

from __future__ import annotations

import pytest

from usa_wa_adapter_legislature.transport import WSLClient, vendored_wsdl

ITEMS = "committee_meeting_service_get_committee_meeting_items_34300.yaml"
CANCELLED = "committee_meeting_service_get_committee_meeting_items_34302_cancelled.yaml"
SERVICE = "CommitteeMeetingService"


def _client() -> WSLClient:
    return WSLClient(SERVICE, wsdl=vendored_wsdl(SERVICE))


async def test_an_agenda_keeps_its_wire_and_its_order(wsl_vcr) -> None:
    """``Order`` restarts under each numbered item, so only the answer's sequence holds the
    outline: 1, a-d, 2, a-c, 3, a-d."""
    with wsl_vcr.use_cassette(ITEMS):
        fetched = await _client().fetch_committee_meeting_items(34300)
    assert b"GetCommitteeMeetingItemsResponse" in fetched.wire
    assert fetched.content_type.startswith("text/xml")
    assert {item["AgendaId"] for item in fetched.records} == {34300}
    assert "".join(item["SortOrderString"] for item in fetched.records) == "1abcd2abc3abcd"


async def test_a_cancelled_meeting_lands_its_empty_answer(wsl_vcr) -> None:
    with wsl_vcr.use_cassette(CANCELLED):
        fetched = await _client().fetch_committee_meeting_items(34302)
    assert fetched.records == []
    assert b"GetCommitteeMeetingItemsResponse" in fetched.wire


async def test_another_service_is_refused() -> None:
    with pytest.raises(ValueError, match="CommitteeMeetingService"):
        await WSLClient("CommitteeService").fetch_committee_meeting_items(1)
