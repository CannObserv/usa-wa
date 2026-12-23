"""Preserved-text staging (#748): run manifests → one row per version of a document.

Every store here is written through the real :class:`TextStore`, its entries shaped as the
harvest records them.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from clearinghouse_core.receipt import StoreReceipt
from clearinghouse_core.textstore import TextStore
from usa_wa_pipeline.staging import bill_text

B = "2025-26"
SOURCE = "usa_wa_bill_text"
HOST = "lawfilesext.leg.wa.gov"
RID = f"bill-text:{B}:Bills:1217-S"


def _listed(name: str = "1217-S", **over: Any) -> dict[str, Any]:
    row = {
        "Name": name,
        "ShortFriendlyName": "Substitute Bill",
        "Biennium": B,
        "LongFriendlyName": "Substitute House Bill 1217",
        "Description": None,
        "Type": "House Bills",
        "Class": "Bills",
        "HtmUrl": f"http://{HOST}/biennium/{B}/Htm/Bills/House Bills/{name}.htm",
        "HtmCreateDate": "2025-02-01T10:00:00",
        "HtmLastModifiedDate": "2025-02-02T10:00:00",
        "PdfUrl": f"http://{HOST}/biennium/{B}/Pdf/Bills/House Bills/{name}.pdf",
        "PdfCreateDate": "2025-02-01T10:00:01",
        "PdfLastModifiedDate": "2025-02-02T10:00:01",
        "BillId": "SHB 1217",
    }
    row.update(over)
    return row


def _run(store: TextStore, run_id: str, *asks: tuple[str, bytes | None, dict[str, Any]]) -> str:
    """One run at ``run_id`` (an ISO time), each ask ``(resource id, body, entry fields)``."""
    run = store.open_run(run_id=run_id.replace(":", ""))
    for resource_id, body, fields in asks:
        extra = {
            "listed_document": _listed(),
            "last_modified": "Sun, 02 Feb 2025 18:00:00 GMT",
            **fields,
        }
        run.record(
            resource_id,
            body,
            url=extra.pop("url", f"https://{HOST}/x.htm"),
            status=extra.pop("status", "ok"),
            fetched_at=datetime.fromisoformat(run_id),
            extra=extra,
        )
    run.close()
    return run_id.replace(":", "")


def _store(tmp_path: Path) -> TextStore:
    return TextStore(tmp_path, SOURCE)


def _receipt(runs: dict[str, list[str]], source: str = SOURCE) -> StoreReceipt:
    return StoreReceipt("a-bucket", "2026-12-26T10:20:00Z", 1, {source: runs})


def _rows(store: TextStore, receipt: StoreReceipt | None = None) -> list[dict[str, Any]]:
    return bill_text.version_rows(store, receipt)


def test_a_captured_document_stages_one_version(tmp_path) -> None:
    store = _store(tmp_path)
    run = _run(store, "2026-12-23T13:32:19", (RID, b"text", {}))
    [row] = _rows(store, _receipt({run: []}))
    sha = store.latest()[RID]["sha256"]
    assert row == {
        "biennium": B,
        "document_class": "Bills",
        "document_name": "1217-S",
        "captured_at": datetime(2026, 12, 23, 13, 32, 19),
        "superseded_at": None,
        "document_type": "House Bills",
        "document_kind": "Substitute Bill",
        "bill_id": "SHB 1217",
        "raw_sha256": sha,
        "raw_uri": f"gs://a-bucket/text/{SOURCE}/objects/{sha[:2]}/{sha}",
        "raw_bytes": 4,
        "htm_url": f"https://{HOST}/x.htm",
        "pdf_url": f"https://{HOST}/biennium/{B}/Pdf/Bills/House%20Bills/1217-S.pdf",
        "document_created_at": datetime(2025, 2, 1, 18),
        "listed_modified_at": datetime(2025, 2, 2, 18),
        "served_modified_at": datetime(2025, 2, 2, 18),
        "source": SOURCE,
        "resource_id": RID,
    }
    assert list(row) == list(bill_text.VERSION_SCHEMA)


def test_a_file_that_changes_and_changes_back_is_three_versions(tmp_path) -> None:
    """D5: a version is an unbroken run of identical bytes, not a distinct hash."""
    store = _store(tmp_path)
    for day, body in ((1, b"one"), (2, b"one"), (3, b"two"), (4, b"one")):
        _run(store, f"2027-01-0{day}T08:45:00", (RID, body, {}))
    rows = _rows(store)
    assert [(r["captured_at"].day, r["superseded_at"]) for r in rows] == [
        (1, datetime(2027, 1, 3, 8, 45)),
        (3, datetime(2027, 1, 4, 8, 45)),
        (4, None),
    ]
    assert rows[0]["raw_sha256"] == rows[2]["raw_sha256"] != rows[1]["raw_sha256"]


def test_versions_follow_the_fetch_time_not_the_run_s_name(tmp_path) -> None:
    """A run by hand can carry any name; the time each file was fetched decides."""
    store = _store(tmp_path)
    _run(store, "2027-01-02T08:45:00", (RID, b"new", {}))
    run = store.open_run(run_id="zz-by-hand")
    run.record(
        RID,
        b"old",
        url="u",
        fetched_at=datetime(2027, 1, 1),
        extra={"listed_document": _listed(), "last_modified": None},
    )
    run.close()
    assert [r["captured_at"].day for r in _rows(store)] == [1, 2]


def test_an_answer_with_no_file_is_no_version(tmp_path) -> None:
    store = _store(tmp_path)
    _run(store, "2027-01-01T08:45:00", (RID, b"one", {}))
    _run(store, "2027-01-02T08:45:00", (RID, None, {"status": "skipped", "not_modified": True}))
    _run(store, "2027-01-03T08:45:00", (RID, None, {"status": "err", "absent": True}))
    absent = f"bill-text:{B}:Bills:9999"
    _run(store, "2027-01-04T08:45:00", (absent, None, {"status": "err", "absent": True}))
    [row] = _rows(store)
    assert (row["resource_id"], row["superseded_at"]) == (RID, None)


def test_dates_and_urls_stay_as_of_capture_and_the_rest_follows_the_document(tmp_path) -> None:
    """Spec § The dataset: type, kind and bill describe the document, so every version takes
    them from its newest entry, a 304 included; the URLs and dates are the version's own."""
    store = _store(tmp_path)
    _run(store, "2027-01-01T08:45:00", (RID, b"one", {"url": "https://h/a.htm"}))
    moved = _listed(HtmLastModifiedDate="2025-03-02T10:00:00", BillId="ESHB 1217")
    _run(
        store,
        "2027-01-02T08:45:00",
        (RID, b"two", {"url": "https://h/b.htm", "listed_document": moved}),
    )
    renamed = _listed(Type="Session Laws", BillId="ESHB 1217", ShortFriendlyName="Session Law")
    _run(
        store,
        "2027-01-03T08:45:00",
        (RID, None, {"status": "skipped", "not_modified": True, "listed_document": renamed}),
    )
    first, second = _rows(store)
    assert (first["htm_url"], second["htm_url"]) == ("https://h/a.htm", "https://h/b.htm")
    assert first["listed_modified_at"] == datetime(2025, 2, 2, 18)
    assert second["listed_modified_at"] == datetime(2025, 3, 2, 18)
    for row in (first, second):
        assert (row["document_type"], row["document_kind"], row["bill_id"]) == (
            "Session Laws",
            "Session Law",
            "ESHB 1217",
        )


def test_only_confirmed_bytes_carry_an_address(tmp_path) -> None:
    store = _store(tmp_path)
    other = f"bill-text:{B}:Bills:1218"
    damaged = f"bill-text:{B}:Bills:1219"
    first = _run(store, "2027-01-01T08:45:00", (RID, b"one", {}), (damaged, b"bad", {}))
    _run(store, "2027-01-02T08:45:00", (other, b"two", {}))
    lost = store.latest()[damaged]["sha256"]
    rows = {r["resource_id"]: r["raw_uri"] for r in _rows(store, _receipt({first: [lost]}))}
    assert rows[RID] is not None
    assert rows[other] is None  # its run is not in the receipt
    assert rows[damaged] is None  # its run is, the object is not


def test_bytes_confirmed_by_any_run_are_confirmed(tmp_path) -> None:
    """The address names the bytes, so the run that sent them doesn't matter."""
    store = _store(tmp_path)
    first = _run(store, "2027-01-01T08:45:00", (RID, b"one", {}))
    _run(store, "2027-01-02T08:45:00", (f"bill-text:{B}:Bills:1218", b"one", {}))
    assert all(r["raw_uri"] for r in _rows(store, _receipt({first: []})))


def test_another_source_s_receipt_confirms_nothing(tmp_path) -> None:
    store = _store(tmp_path)
    run = _run(store, "2027-01-01T08:45:00", (RID, b"one", {}))
    [row] = _rows(store, _receipt({run: []}, source="usa_wa_ocr_statute"))
    assert row["raw_uri"] is None


def test_an_unconfirmed_newer_version_still_closes_the_older(tmp_path) -> None:
    """What was replaced was replaced, whether or not the replacement is off the host yet: a
    published ``superseded_at`` never moves again."""
    store = _store(tmp_path)
    first = _run(store, "2027-01-01T08:45:00", (RID, b"one", {}))
    _run(store, "2027-01-02T08:45:00", (RID, b"two", {}))
    old, new = _rows(store, _receipt({first: []}))
    assert (old["superseded_at"], old["raw_uri"] is None) == (datetime(2027, 1, 2, 8, 45), False)
    assert new["raw_uri"] is None


def test_what_wsl_or_the_server_left_out_is_null(tmp_path) -> None:
    store = _store(tmp_path)
    bare = _listed(
        PdfUrl=None, BillId=None, HtmCreateDate="0001-01-01T00:00:00", HtmLastModifiedDate=None
    )
    _run(
        store, "2027-01-01T08:45:00", (RID, b"one", {"listed_document": bare, "last_modified": "?"})
    )
    [row] = _rows(store)
    for column in (
        "pdf_url",
        "bill_id",
        "document_created_at",
        "listed_modified_at",
        "served_modified_at",
    ):
        assert row[column] is None, column


def test_a_pdf_off_the_file_server_keeps_its_listed_url(tmp_path) -> None:
    store = _store(tmp_path)
    odd = _listed(PdfUrl="http://example.test/a b.pdf")
    _run(store, "2027-01-01T08:45:00", (RID, b"one", {"listed_document": odd}))
    assert _rows(store)[0]["pdf_url"] == "http://example.test/a b.pdf"


def test_a_manifest_that_does_not_parse_costs_its_own_rows_only(tmp_path) -> None:
    store = _store(tmp_path)
    _run(store, "2027-01-01T08:45:00", (RID, b"one", {}))
    (store.runs_dir / "20270102.json").write_text('{"entries": [')
    assert len(_rows(store)) == 1


def test_rows_sort_by_document_then_time_and_an_empty_store_is_empty(tmp_path) -> None:
    store = _store(tmp_path)
    assert _rows(store) == []
    amendment = f"bill-text:{B}:Amendments:1217 AMH A: B"
    _run(store, "2027-01-01T08:45:00", (RID, b"one", {}), (amendment, b"two", {}))
    _run(store, "2027-01-02T08:45:00", (RID, b"three", {}))
    assert [
        (r["document_class"], r["document_name"], r["captured_at"].day) for r in _rows(store)
    ] == [
        ("Amendments", "1217 AMH A: B", 1),
        ("Bills", "1217-S", 1),
        ("Bills", "1217-S", 2),
    ]
