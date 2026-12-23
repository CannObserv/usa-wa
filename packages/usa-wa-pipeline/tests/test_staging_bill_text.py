"""Preserved-text staging (#748): run manifests → one row per version of a document.

Every store here is written through the real :class:`TextStore`, its entries shaped as the
harvest records them.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest

from clearinghouse_core.receipt import StoreReceipt
from clearinghouse_core.textstore import TextStore
from usa_wa_pipeline.frames import typed_relation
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
        "run_id": run,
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


DAMAGE = {
    "cut short": b'{"entries": [',
    "not text": b'{"entries": "\xff"}',
    "another shape": b"[]",
    "no entries": b'{"run_id": "r"}',
    "an entry without its list row": (
        b'{"run_id": "r", "entries": [{"resource_id": "bill-text:2025-26:Bills:1", "sha256": "a",'
        b' "status": "ok", "bytes": 1, "url": "u", "fetched_at": "2027-01-02T08:45:00Z"}]}'
    ),
}


@pytest.mark.parametrize("body", DAMAGE.values(), ids=DAMAGE)
def test_a_damaged_manifest_never_fails_the_build(tmp_path, body) -> None:
    """A failed staging model would hold back every dataset, the legislators' included."""
    store = _store(tmp_path)
    run = _run(store, "2027-01-01T08:45:00", (RID, b"one", {}))
    (store.runs_dir / "20270102.json").write_bytes(body)
    assert [r["resource_id"] for r in _rows(store)] == [RID]
    assert bill_text.unread_runs(store, None) == ["20270102"]
    assert bill_text.unread_runs(store, _receipt({run: []})) == ["20270102"]


def _two_versions(tmp_path) -> tuple[TextStore, str, str, list[dict[str, Any]]]:
    """A document captured twice, and the rows built from both runs, both confirmed."""
    store = _store(tmp_path)
    first = _run(store, "2027-01-01T08:45:00", (RID, b"one", {}))
    second = _run(store, "2027-01-02T08:45:00", (RID, b"two", {}))
    return store, first, second, _rows(store, _receipt({first: [], second: []}))


@pytest.mark.parametrize("uploaded", [True, False], ids=["confirmed", "never uploaded"])
@pytest.mark.parametrize("damage", ["damaged", "gone"])
def test_a_run_that_cannot_be_read_keeps_the_versions_it_gave(tmp_path, damage, uploaded) -> None:
    """Built from the rest alone, a replaced text would be the newest one again (CR 1, 2)."""
    store, first, second, _ = _two_versions(tmp_path)
    receipt = _receipt({first: [], **({second: []} if uploaded else {})})
    built = _rows(store, receipt)
    assert (built[1]["raw_uri"] is not None) == uploaded
    path = store.runs_dir / f"{second}.json"
    path.write_text("{") if damage == "damaged" else path.unlink()
    assert bill_text.version_rows(store, receipt, built=built) == built


def test_an_address_once_given_stands_though_no_receipt_names_its_run(tmp_path) -> None:
    """Nothing in the bucket is deleted, so a published version isn't withdrawn because its
    run was lost here and the loss accepted (CR 3)."""
    store, first, second, built = _two_versions(tmp_path)
    (store.runs_dir / f"{first}.json").unlink()
    assert bill_text.version_rows(store, _receipt({second: []}), built=built) == built


def test_an_address_stands_when_the_run_that_confirmed_it_is_damaged(tmp_path) -> None:
    """The version names the run that first brought its bytes, lost before its upload; a later
    run confirmed them, and is the one damaged now (CR 3)."""
    store = _store(tmp_path)
    lost = _run(store, "2027-01-01T08:45:00", (RID, b"one", {}))
    built = _rows(store, _receipt({}))
    (store.runs_dir / f"{lost}.json").unlink()
    again = _run(store, "2027-01-02T08:45:00", (RID, b"one", {}))
    receipt = _receipt({again: []})
    built = bill_text.version_rows(store, receipt, built=built)
    assert (built[0]["run_id"], built[0]["raw_uri"] is not None) == (lost, True)
    (store.runs_dir / f"{again}.json").write_text("{")
    assert bill_text.version_rows(store, receipt, built=built) == built


def test_an_address_the_receipt_says_is_missing_is_withdrawn(tmp_path) -> None:
    store, first, second, built = _two_versions(tmp_path)
    receipt = _receipt({first: [built[0]["raw_sha256"]], second: []})
    rows = bill_text.version_rows(store, receipt, built=built)
    assert [r["raw_uri"] for r in rows] == [None, built[1]["raw_uri"]]


def test_a_document_goes_on_from_a_version_whose_run_is_lost(tmp_path) -> None:
    """The repair for a damaged manifest is to move it out and fetch its documents again: the
    dates already published must not move, and the bytes get their address back."""
    store, first, second, built = _two_versions(tmp_path)
    (store.runs_dir / f"{second}.json").unlink()
    again = _run(store, "2027-01-05T08:45:00", (RID, b"two", {}))
    last = _run(store, "2027-01-06T08:45:00", (RID, b"three", {}))
    rows = bill_text.version_rows(store, _receipt({first: [], again: [], last: []}), built=built)
    assert [(r["captured_at"].day, r["superseded_at"]) for r in rows] == [
        (1, datetime(2027, 1, 2, 8, 45)),
        (2, datetime(2027, 1, 6, 8, 45)),
        (6, None),
    ]
    assert all(r["raw_uri"] for r in rows)


def test_a_run_that_can_be_read_is_never_taken_from_the_last_build(tmp_path) -> None:
    """So a mistake in a past build is corrected by the next, not carried for good."""
    store, first, second, built = _two_versions(tmp_path)
    wrong = [{**row, "captured_at": datetime(2020, 1, 1), "bill_id": "WRONG"} for row in built]
    receipt = _receipt({first: [], second: []})
    assert bill_text.version_rows(store, receipt, built=wrong) == built


def test_with_no_receipt_at_all_what_was_confirmed_keeps_its_address(tmp_path) -> None:
    """Nothing in the bucket is ever deleted; an empty dataset would hold back every other."""
    store, _, _, built = _two_versions(tmp_path)
    _run(store, "2027-01-03T08:45:00", (RID, b"three", {}))
    rows = bill_text.version_rows(store, None, built=built)
    assert [r["raw_uri"] for r in rows] == [built[0]["raw_uri"], built[1]["raw_uri"], None]


def test_a_confirmed_run_this_host_has_lost_is_unread(tmp_path) -> None:
    store = _store(tmp_path)
    first = _run(store, "2027-01-01T08:45:00", (RID, b"one", {}))
    assert bill_text.unread_runs(store, _receipt({first: []})) == []
    assert bill_text.unread_runs(store, _receipt({first: [], "20270102": []})) == ["20270102"]


def test_the_last_build_is_read_whatever_columns_it_lacks(tmp_path) -> None:
    """A column added while a run is unread must not cost the versions carried (CR 2)."""
    store, first, second, built = _two_versions(tmp_path)
    con = duckdb.connect()
    relation = '"memory"."main"."v"'
    assert bill_text.last_built(con, relation) == []
    typed_relation(con, built, bill_text.VERSION_SCHEMA).create("v")
    assert bill_text.last_built(con, relation) == built
    con.execute("alter table v drop column pdf_url")
    (store.runs_dir / f"{second}.json").unlink()
    rows = bill_text.version_rows(
        store, _receipt({first: []}), built=bill_text.last_built(con, relation)
    )
    assert [(r["captured_at"].day, r["pdf_url"] is None) for r in rows] == [(1, False), (2, True)]
    con.execute("create table old as select 1 as another_shape")
    assert bill_text.last_built(con, "old") == []


def test_padding_in_wsl_s_codes_makes_no_second_document(tmp_path) -> None:
    store = _store(tmp_path)
    _run(store, "2027-01-01T08:45:00", (RID, b"one", {}))
    _run(store, "2027-01-02T08:45:00", (f"bill-text:{B}:Bills :1217-S ", b"two", {}))
    rows = _rows(store)
    assert [(r["document_class"], r["document_name"]) for r in rows] == [("Bills", "1217-S")] * 2
    assert rows[0]["superseded_at"] == rows[1]["captured_at"]


def test_a_blank_name_stages_as_it_is_and_never_fails_the_build(tmp_path) -> None:
    """CR 11: trimmed to null, it couldn't be sorted, and every dataset waited."""
    store = _store(tmp_path)
    _run(store, "2027-01-01T08:45:00", (RID, b"one", {}), (f"bill-text:{B}:Bills:  ", b"x", {}))
    assert [r["document_name"] for r in _rows(store)] == ["  ", "1217-S"]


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
