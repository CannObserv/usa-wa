"""``legislative_document_versions`` (#748): staged versions ⨝ WSL's newest lists ⨝ the bills."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from usa_wa_pipeline.conformed import documents
from usa_wa_pipeline.staging.amendments import AMENDMENT_DOCUMENT_SCHEMA, BILL_DOCUMENT_SCHEMA
from usa_wa_pipeline.staging.bill_text import VERSION_SCHEMA

B = "2025-26"
SHA = "ab" + "c" * 62


def version(name: str = "1217-S", **over: Any) -> dict[str, Any]:
    row = dict.fromkeys(VERSION_SCHEMA)
    row.update(
        biennium=B,
        document_class="Bills",
        document_name=name,
        captured_at=datetime(2026, 12, 23),
        document_type="House Bills",
        document_kind="Substitute Bill",
        bill_id="SHB 1217",
        raw_sha256=SHA,
        raw_uri=f"gs://b/text/usa_wa_bill_text/objects/ab/{SHA}",
        raw_bytes=10,
        htm_url="h",
        pdf_url="p",
        source="usa_wa_bill_text",
        resource_id=f"bill-text:{B}:Bills:{name}",
    )
    row.update(over)
    return row


def bill_document(name: str = "1217-S", **over: Any) -> dict[str, Any]:
    row = dict.fromkeys(BILL_DOCUMENT_SCHEMA)
    row.update(
        biennium=B,
        name=name,
        document_type="House Bills",
        short_friendly_name="Substitute Bill",
        bill_id="SHB 1217",
    )
    row.update(over)
    return row


def amendment_document(name: str, **over: Any) -> dict[str, Any]:
    row = dict.fromkeys(AMENDMENT_DOCUMENT_SCHEMA)
    row.update(
        biennium=B, name=name, chamber="House", short_friendly_name="Striker", bill_id="HB 1"
    )
    row.update(over)
    return row


BILLS = [{"biennium": B, "bill_id": "SHB 1217", "bill_key": f"bill:{B}:1217"}]


def build(versions, *, bills=(), amendments=(), bill_versions=BILLS):
    return documents.document_version_rows(
        versions,
        bill_documents=list(bills),
        amendment_documents=list(amendments),
        bill_versions=bill_versions,
    )


def test_a_confirmed_version_publishes_with_its_bill() -> None:
    [row], counters = build([version()], bills=[bill_document()])
    assert row == {
        "biennium": B,
        "document_class": "Bills",
        "document_name": "1217-S",
        "captured_at": datetime(2026, 12, 23),
        "superseded_at": None,
        "document_type": "House Bills",
        "document_kind": "Substitute Bill",
        "bill_id": "SHB 1217",
        "bill_key": f"bill:{B}:1217",
        "raw_sha256": SHA,
        "raw_uri": f"gs://b/text/usa_wa_bill_text/objects/ab/{SHA}",
        "raw_bytes": 10,
        "htm_url": "h",
        "pdf_url": "p",
        "document_created_at": None,
        "listed_modified_at": None,
        "served_modified_at": None,
        "source": "usa_wa_legislature",
        "resource_id": f"bill-documents:{B}",
    }
    assert list(row) == list(documents.DOCUMENT_VERSION_SCHEMA)
    assert counters == {
        "published": 1,
        "unconfirmed": 0,
        "unlisted": 0,
        "bill_unmatched": 0,
        "unknown_class": 0,
    }


def test_an_unconfirmed_version_is_left_out_and_counted() -> None:
    """Anti-goal: an address that doesn't resolve is never published."""
    rows, counters = build([version(raw_uri=None), version("1218")], bills=[bill_document()])
    assert [r["document_name"] for r in rows] == ["1218"]
    assert counters["unconfirmed"] == 1


def test_the_newest_list_names_every_version_s_type_kind_and_bill() -> None:
    listed = bill_document(
        document_type="Session Laws", short_friendly_name="Session Law", bill_id="ESHB 1217"
    )
    versions = [version(), version(captured_at=datetime(2027, 1, 12))]
    rows, counters = build(versions, bills=[listed])
    for row in rows:
        assert (row["document_type"], row["document_kind"], row["bill_id"], row["bill_key"]) == (
            "Session Laws",
            "Session Law",
            "ESHB 1217",
            None,
        )
    assert counters["bill_unmatched"] == 2


def test_a_document_that_left_the_list_keeps_its_rows() -> None:
    [row], counters = build([version()])
    assert (row["document_kind"], row["bill_key"]) == ("Substitute Bill", f"bill:{B}:1217")
    assert counters["unlisted"] == 1


def test_an_amendment_takes_its_own_list() -> None:
    """A bill and an amendment can share a name: the class picks the list."""
    amendment = version("X", document_class="Amendments", document_kind="as captured")
    rows, _ = build([amendment], bills=[bill_document("X")], amendments=[amendment_document("X")])
    [row] = rows
    assert (row["document_type"], row["document_kind"], row["bill_id"]) == (
        "House",
        "Striker",
        "HB 1",
    )
    assert row["resource_id"] == f"amendment-documents:{B}"


def test_a_class_nobody_has_seen_is_left_out_and_counted() -> None:
    """It names no list to cite, and must not fail a build every other dataset waits on;
    staging warns."""
    rows, counters = build([version(document_class="Digests"), version()], bills=[bill_document()])
    assert [r["document_class"] for r in rows] == ["Bills"]
    assert counters["unknown_class"] == 1


def test_a_document_with_no_bill_is_not_unmatched() -> None:
    [row], counters = build([version(bill_id=None)], bills=[bill_document(bill_id=None)])
    assert row["bill_key"] is None
    assert counters["bill_unmatched"] == 0
