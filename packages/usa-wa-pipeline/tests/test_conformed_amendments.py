"""The conformed amendments tier (#719): staging ⨝ bill_versions ⨝ the sponsor crosswalks."""

from datetime import datetime
from typing import Any

from usa_wa_pipeline.conformed import amendments
from usa_wa_pipeline.conformed.legislation import SPONSOR_KINDS
from usa_wa_pipeline.staging.amendments import AMENDMENT_DOCUMENT_SCHEMA, AMENDMENT_SCHEMA
from usa_wa_pipeline.staging.wsl import COMMITTEE_SCHEMA, SPONSOR_SCHEMA

B = "2025-26"
WSL = "usa_wa_legislature"
PERSONS = {f"{WSL}:100": "P100", f"{WSL}:101": "P101", f"{WSL}:102": "P102"}
ORGS = {f"{WSL}:31649": "O31649", f"{WSL}:31650": "O31650"}


def staged_amendment(name: str = "5195-S AMH THAR H2391.1", **over: Any) -> dict[str, Any]:
    row = dict.fromkeys(AMENDMENT_SCHEMA)
    row.update(
        year=2025,
        biennium=B,
        name=name,
        floor_number=1457,
        ordinal=1,
        bill_id="SSB 5195",
        bill_number=5195,
        legislative_session="2025 Regular Session",
        amendment_type="Floor",
        agency="House",
        sponsor_name="Tharinger",
        description="Striker",
        drafter="H2391.1",
        floor_action="ADOPTED",
        floor_action_date=datetime(2025, 4, 27),
        document_exists=True,
        htm_url="h",
        pdf_url="p",
        source=WSL,
        resource_id="amendments:2025",
    )
    row.update(over)
    return row


def staged_document(name: str = "5195-S AMH THAR H2391.1", **over: Any) -> dict[str, Any]:
    row = dict.fromkeys(AMENDMENT_DOCUMENT_SCHEMA)
    row.update(biennium=B, name=name, chamber="House", bill_id="SSB 5195", copies=1)
    row.update(over)
    return row


def member(member_id: str, last: str, first: str, agency: str = "House", **over: Any):
    row = dict.fromkeys(SPONSOR_SCHEMA)
    row.update(biennium=B, member_id=member_id, agency=agency, first_name=first, last_name=last)
    row.update(over)
    return row


def committee(committee_id: str, name: str, agency: str, **over: Any) -> dict[str, Any]:
    row = dict.fromkeys(COMMITTEE_SCHEMA)
    row.update(biennium=B, committee_id=committee_id, agency=agency, name=name)
    row.update(over)
    return row


def version(bill_id: str = "SSB 5195", **over: Any) -> dict[str, Any]:
    row = {"biennium": B, "bill_id": bill_id, "entity_id": "V1", "bill_key": f"bill:{B}:5195"}
    row.update(over)
    return row


def build(
    staged: list[dict[str, Any]],
    *,
    documents: list[dict[str, Any]] | None = None,
    members: list[dict[str, Any]] | None = None,
    committees: list[dict[str, Any]] | None = None,
    versions: list[dict[str, Any]] | None = None,
):
    return amendments.amendment_rows(
        staged,
        documents=[staged_document()] if documents is None else documents,
        members=[member("100", "Tharinger", "Steve")] if members is None else members,
        committees=[] if committees is None else committees,
        versions=[version()] if versions is None else versions,
        persons=PERSONS,
        orgs=ORGS,
    )


def test_a_member_sponsor_resolves_with_the_bill_and_the_chamber() -> None:
    rows, counters = build([staged_amendment()])
    [row] = rows
    assert row == {
        "biennium": B,
        "year": 2025,
        "name": "5195-S AMH THAR H2391.1",
        "floor_number": 1457,
        "ordinal": 1,
        "bill_id": "SSB 5195",
        "bill_number": 5195,
        "bill_key": "bill:2025-26:5195",
        "bill_version_entity_id": "V1",
        "legislative_session": "2025 Regular Session",
        "amendment_type": "Floor",
        "agency": "House",
        "chamber": "House",
        "sponsor_name": "Tharinger",
        "sponsor_kind": "person",
        "sponsor_wsl_id": "100",
        "sponsor_entity_id": "P100",
        "sponsor_resolution": "resolved",
        "description": "Striker",
        "drafter": "H2391.1",
        "floor_action": "ADOPTED",
        "floor_action_date": datetime(2025, 4, 27),
        "document_exists": True,
        "htm_url": "h",
        "pdf_url": "p",
        "source": WSL,
        "resource_id": "amendments:2025",
    }
    assert list(row) == list(amendments.AMENDMENTS_SCHEMA)
    assert counters["published"] == 1
    assert counters["resolved"] == 1


def test_a_namesake_resolves_on_the_initialled_form_only() -> None:
    """The wire writes a same-chamber namesake ``Wilson, C.`` (Q4)."""
    members = [member("100", "Wilson", "Claire"), member("101", "Wilson", "Lisa")]
    staged = [
        staged_amendment("A", sponsor_name="Wilson, C."),
        staged_amendment("B", sponsor_name="Wilson"),
    ]
    rows, counters = build(staged, members=members, documents=[])
    assert [(r["name"], r["sponsor_resolution"], r["sponsor_wsl_id"]) for r in rows] == [
        ("A", "resolved", "100"),
        ("B", "ambiguous", None),
    ]
    assert counters["ambiguous"] == 1


def test_a_member_is_matched_within_the_floor_s_chamber_only() -> None:
    members = [member("100", "Tharinger", "Steve", "Senate")]
    rows, counters = build([staged_amendment()], members=members)
    assert [(r["sponsor_resolution"], r["sponsor_kind"]) for r in rows] == [("unmatched", None)]
    assert counters["unmatched"] == 1


def test_a_member_listed_twice_is_one_candidate() -> None:
    """stg_wsl_sponsors may repeat a member; candidates are distinct ids."""
    members = [member("100", "Tharinger", "Steve"), member("100", "Tharinger", "Steve")]
    rows, _ = build([staged_amendment()], members=members)
    assert rows[0]["sponsor_resolution"] == "resolved"


def test_a_committee_sponsor_resolves_in_the_document_s_chamber() -> None:
    """E1: Transportation exists in both chambers; the document's Type picks one."""
    staged = [
        staged_amendment(
            "1264-S AMS TRAN S2768.1",
            amendment_type="Committee",
            agency=None,
            sponsor_name="Transportation",
        )
    ]
    committees = [
        committee("31649", "Transportation", "House"),
        committee("31650", "Transportation", "Senate"),
    ]
    documents = [staged_document("1264-S AMS TRAN S2768.1", chamber="Senate")]
    rows, counters = build(staged, documents=documents, committees=committees)
    [row] = rows
    assert (row["chamber"], row["sponsor_kind"], row["sponsor_wsl_id"]) == (
        "Senate",
        "committee",
        "31650",
    )
    assert row["sponsor_entity_id"] == "O31650"
    assert counters["resolved"] == 1


def test_without_a_document_a_committee_name_in_both_chambers_is_ambiguous() -> None:
    staged = [
        staged_amendment(agency=None, amendment_type="Committee", sponsor_name="Transportation")
    ]
    committees = [
        committee("31649", "Transportation", "House"),
        committee("31650", "Transportation", "Senate"),
    ]
    rows, counters = build(staged, documents=[], committees=committees)
    assert [(r["chamber"], r["sponsor_resolution"]) for r in rows] == [(None, "ambiguous")]
    assert counters["ambiguous"] == 1


def test_without_a_document_a_committee_unique_by_name_resolves() -> None:
    staged = [staged_amendment(agency=None, sponsor_name="Housing")]
    rows, _ = build(staged, documents=[], committees=[committee("31649", "Housing", "House")])
    assert [(r["sponsor_kind"], r["sponsor_wsl_id"]) for r in rows] == [("committee", "31649")]


def test_a_committee_in_another_biennium_is_no_candidate() -> None:
    staged = [staged_amendment(agency=None, sponsor_name="Housing")]
    committees = [committee("31649", "Housing", "House", biennium="2023-24")]
    rows, _ = build(staged, committees=committees)
    assert rows[0]["sponsor_resolution"] == "unmatched"


def test_no_sponsor_name_is_none_not_a_refusal() -> None:
    rows, counters = build([staged_amendment(sponsor_name=None, agency=None)])
    assert [(r["sponsor_resolution"], r["sponsor_kind"]) for r in rows] == [("none", None)]
    assert counters["none"] == 1


def test_a_resolved_sponsor_the_crosswalk_lacks_publishes_without_an_entity() -> None:
    rows, counters = build([staged_amendment()], members=[member("999", "Tharinger", "Steve")])
    [row] = rows
    assert (row["sponsor_resolution"], row["sponsor_wsl_id"], row["sponsor_entity_id"]) == (
        "resolved",
        "999",
        None,
    )
    assert counters["sponsor_unregistered"] == 1


def test_a_bill_no_version_matches_publishes_with_no_bill_key_and_is_counted() -> None:
    rows, counters = build([staged_amendment(bill_id="HR 4602")])
    assert [(r["bill_key"], r["bill_version_entity_id"]) for r in rows] == [(None, None)]
    assert counters["bill_unmatched"] == 1


def test_a_document_is_joined_on_biennium_and_name() -> None:
    documents = [staged_document(biennium="2023-24", chamber="Senate")]
    rows, _ = build([staged_amendment()], documents=documents)
    assert rows[0]["chamber"] is None


def test_rows_keep_the_staged_order() -> None:
    staged = [staged_amendment("A"), staged_amendment("A", ordinal=2), staged_amendment("B")]
    rows, _ = build(staged)
    assert [(r["name"], r["ordinal"]) for r in rows] == [("A", 1), ("A", 2), ("B", 1)]


def test_the_vocabularies() -> None:
    assert amendments.SPONSOR_RESOLUTIONS == ("resolved", "ambiguous", "unmatched", "none")
    assert SPONSOR_KINDS == ("person", "committee")
