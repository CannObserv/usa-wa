"""``CommitteeActionService`` transport (#649): the two archival pulls and their offline parse.

Cassettes are #643's recordings, reused (the WSDL GET plus one operation each, cookies and
the research ``User-Agent`` dropped), and one new recording for the reported-out list.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from usa_wa_adapter_legislature.transport import WSLClient

EXEC_5167 = "committee_action_service_get_committee_executive_actions_by_bill_2025-26_5167.yaml"
EXEC_1305 = "committee_action_service_get_committee_executive_actions_by_bill_2001-02_1305.yaml"
REPORTED = (
    "committee_action_service_get_legislation_reported_out_of_committee_"
    "senate_ways_and_means_2025-03-24.yaml"
)


def _signatures(action: dict) -> list[dict]:
    recommendations = (action.get("CommitteeRecommendations") or {}).get(
        "CommitteeRecommendation"
    ) or []
    return [
        signature
        for recommendation in recommendations
        for signature in ((recommendation.get("Signatures") or {}).get("Signature") or [])
    ]


async def test_exec_actions_keep_the_wire_and_carry_titled_signatures(wsl_vcr) -> None:
    with wsl_vcr.use_cassette(EXEC_5167):
        fetched = await WSLClient("CommitteeActionService").fetch_committee_executive_actions(
            "2025-26", 5167
        )
    assert b"GetCommitteeExecutiveActionsByBillResponse" in fetched.wire
    assert fetched.content_type.startswith("text/xml")
    committees = {action["Committee"]["Id"] for action in fetched.records}
    assert 456 in committees  # Senate Ways & Means, #643's measured sample
    signers = {(s["MemberId"], s["Position"]) for a in fetched.records for s in _signatures(a)}
    assert (18265, "Chair") in signers
    assert (29101, "Ranking Member, Operating") in signers


async def test_a_bill_with_no_actions_lands_its_empty_answer(wsl_vcr) -> None:
    """Below the 2003-04 floor WSL answers an empty result, not a fault: the wire is kept,
    so the archive says the bill was asked about."""
    with wsl_vcr.use_cassette(EXEC_1305):
        fetched = await WSLClient("CommitteeActionService").fetch_committee_executive_actions(
            "2001-02", 1305
        )
    assert fetched.records == []
    assert b"GetCommitteeExecutiveActionsByBillResponse" in fetched.wire


async def test_exec_actions_round_trip_offline(wsl_vcr) -> None:
    with wsl_vcr.use_cassette(EXEC_5167):
        client = WSLClient("CommitteeActionService")
        fetched = await client.fetch_committee_executive_actions("2025-26", 5167)
        assert await client.parse_committee_executive_actions(fetched.wire) == fetched.records


async def test_reported_out_lists_bills_and_round_trips(wsl_vcr) -> None:
    with wsl_vcr.use_cassette(REPORTED):
        client = WSLClient("CommitteeActionService")
        fetched = await client.fetch_legislation_reported_out_of_committee(
            "Ways & Means", "Senate", datetime(2025, 3, 24), datetime(2025, 3, 28, 23, 59, 59)
        )
        assert await client.parse_legislation_reported_out_of_committee(fetched.wire) == (
            fetched.records
        )
    assert fetched.records
    assert all(isinstance(row["BillNumber"], int) for row in fetched.records)
    assert {row["Biennium"] for row in fetched.records} == {"2025-26"}


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("fetch_committee_executive_actions", ("2025-26", 5167)),
        ("parse_committee_executive_actions", (b"",)),
        (
            "fetch_legislation_reported_out_of_committee",
            ("Rules", "Senate", datetime(2025, 1, 13), datetime(2025, 1, 14)),
        ),
        ("parse_legislation_reported_out_of_committee", (b"",)),
    ],
)
async def test_the_wrong_service_is_refused(method: str, args: tuple) -> None:
    with pytest.raises(ValueError, match="CommitteeActionService"):
        await getattr(WSLClient("CommitteeService"), method)(*args)
