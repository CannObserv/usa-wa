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


def test_a_namesake_resolves_on_the_initialled_form() -> None:
    """The wire writes a same-chamber namesake ``Wilson, C.`` (Q4)."""
    members = [member("100", "Wilson", "Claire"), member("101", "Wilson", "Lisa")]
    staged = [
        staged_amendment("A", sponsor_name="Wilson, C."),
        staged_amendment("B", sponsor_name="Wilson, L."),
    ]
    rows, _ = build(staged, members=members, documents=[])
    assert [(r["name"], r["sponsor_resolution"], r["sponsor_wsl_id"]) for r in rows] == [
        ("A", "resolved", "100"),
        ("B", "resolved", "101"),
    ]


def test_a_bare_namesake_resolves_to_the_one_never_written_with_an_initial() -> None:
    """2007-08 House: ``Sullivan, B.`` is Brian, and the bare ``Sullivan`` (drafting code SULP
    on 9 of its 10 rows) is Pat, the one namesake the biennium never writes with an initial."""
    members = [member("7240", "Sullivan", "Brian"), member("1218", "Sullivan", "Pat")]
    staged = [
        staged_amendment("A", sponsor_name="Sullivan, B."),
        staged_amendment("B", sponsor_name="Sullivan"),
    ]
    rows, counters = build(staged, members=members, documents=[])
    assert [(r["name"], r["sponsor_resolution"], r["sponsor_wsl_id"]) for r in rows] == [
        ("A", "resolved", "7240"),
        ("B", "resolved", "1218"),
    ]
    assert (counters["ambiguous"], counters["sponsor_eliminated"]) == (0, 1)


def test_a_stub_is_no_candidate_sponsor() -> None:
    """#755: a member listed as a stub that biennium (a chamber mover's old chamber, or a
    departure) is not one of the chamber's members, whatever fields the row carries."""
    members = [member("7240", "Sullivan", "Brian", stub=True), member("1218", "Sullivan", "Pat")]
    rows, counters = build(
        [staged_amendment("B", sponsor_name="Sullivan")], members=members, documents=[]
    )
    assert [(r["sponsor_resolution"], r["sponsor_wsl_id"]) for r in rows] == [("resolved", "1218")]
    assert counters["ambiguous"] == 0


def test_a_bare_namesake_stays_ambiguous_when_no_initial_is_written() -> None:
    members = [member("7240", "Sullivan", "Brian"), member("1218", "Sullivan", "Pat")]
    rows, counters = build(
        [staged_amendment("B", sponsor_name="Sullivan")], members=members, documents=[]
    )
    assert [(r["sponsor_resolution"], r["sponsor_wsl_id"]) for r in rows] == [("ambiguous", None)]
    assert counters["sponsor_eliminated"] == 0


def test_a_bare_namesake_stays_ambiguous_when_two_remain() -> None:
    """2027-28 House seats three Bergs: one initial written leaves two candidates."""
    members = [
        member("1", "Berg", "April"),
        member("2", "Berg", "David"),
        member("3", "Berg", "Reedy"),
    ]
    staged = [
        staged_amendment("A", sponsor_name="Berg, A."),
        staged_amendment("B", sponsor_name="Berg"),
    ]
    rows, _ = build(staged, members=members, documents=[])
    assert [r["sponsor_resolution"] for r in rows] == ["resolved", "ambiguous"]


def test_an_initial_eliminates_only_within_its_biennium_and_chamber() -> None:
    members = [
        member("7240", "Sullivan", "Brian"),
        member("1218", "Sullivan", "Pat"),
        member("7240", "Sullivan", "Brian", biennium="2005-06"),
        member("1218", "Sullivan", "Pat", biennium="2005-06"),
        member("9", "Sullivan", "Bea", "Senate"),
    ]
    staged = [
        staged_amendment("A", biennium="2005-06", sponsor_name="Sullivan, B."),
        staged_amendment("B", sponsor_name="Sullivan"),
        staged_amendment("C", agency="Senate", sponsor_name="Sullivan, B."),
    ]
    rows, _ = build(staged, members=members, documents=[])
    assert [(r["name"], r["sponsor_resolution"]) for r in rows] == [
        ("A", "resolved"),
        ("B", "ambiguous"),
        ("C", "resolved"),
    ]


def test_an_ambiguous_initial_eliminates_no_one() -> None:
    """``Hunt, S.`` naming two members says nothing about which one it is."""
    members = [
        member("1", "Hunt", "Sam"),
        member("2", "Hunt", "Sara"),
        member("3", "Hunt", "Graham"),
    ]
    staged = [
        staged_amendment("A", sponsor_name="Hunt, S."),
        staged_amendment("B", sponsor_name="Hunt"),
    ]
    rows, _ = build(staged, members=members, documents=[])
    assert [r["sponsor_resolution"] for r in rows] == ["ambiguous", "ambiguous"]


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
    """Another biennium's document is not this row's: the floor row keeps its own agency."""
    documents = [staged_document(biennium="2023-24", chamber="Senate")]
    rows, _ = build([staged_amendment()], documents=documents)
    assert rows[0]["chamber"] == "House"


def test_a_floor_amendment_without_a_document_takes_its_agency_as_chamber() -> None:
    """15 rows WSL serves ``DocumentExists=false``; agency agrees with the document's chamber
    on all 29,212 floor rows that have both (2026-12-19)."""
    rows, _ = build([staged_amendment(agency="Senate", document_exists=False)], documents=[])
    assert rows[0]["chamber"] == "Senate"


def test_a_committee_amendment_without_a_document_has_no_chamber() -> None:
    staged = [staged_amendment(amendment_type="Committee", agency=None, sponsor_name=None)]
    rows, _ = build(staged, documents=[])
    assert rows[0]["chamber"] is None


def test_the_document_s_chamber_wins_over_the_agency() -> None:
    rows, _ = build(
        [staged_amendment(agency="House")], documents=[staged_document(chamber="Senate")]
    )
    assert rows[0]["chamber"] == "Senate"


def test_rows_keep_the_staged_order() -> None:
    staged = [staged_amendment("A"), staged_amendment("A", ordinal=2), staged_amendment("B")]
    rows, _ = build(staged)
    assert [(r["name"], r["ordinal"]) for r in rows] == [("A", 1), ("A", 2), ("B", 1)]


def test_the_vocabularies() -> None:
    assert amendments.SPONSOR_RESOLUTIONS == ("resolved", "ambiguous", "unmatched", "none")
    assert SPONSOR_KINDS == ("person", "committee")
