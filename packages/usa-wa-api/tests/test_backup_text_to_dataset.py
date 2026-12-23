"""From the backup to the dataset (#748): what the pipeline publishes is what the bucket holds.

The backup writes the objects and the receipt; the pipeline, which can't ask the bucket, works
out each address from the receipt. Neither imports the other, so this is what holds the two
to one layout.
"""

from __future__ import annotations

import hashlib

import pytest
from gcs_fakes import FakeBucket, FakeClient

from clearinghouse_core.textstore import TextStore
from usa_wa_adapter_legislature.bill_text.coverage import BILL_TEXT_SOURCE_SLUG
from usa_wa_api.backup.text_upload import upload_text
from usa_wa_pipeline import text_receipt
from usa_wa_pipeline.staging.bill_text import version_rows

LISTED = {
    "Type": "House Bills",
    "ShortFriendlyName": "Original Bill",
    "BillId": "HB 1",
    "PdfUrl": None,
    "HtmCreateDate": None,
    "HtmLastModifiedDate": None,
}


def _harvest(store: TextStore, run_id: str, bodies: dict[str, bytes]) -> None:
    run = store.open_run(run_id)
    for name, body in bodies.items():
        run.record(
            f"bill-text:2025-26:Bills:{name}", body, url="u", extra={"listed_document": LISTED}
        )
    run.close()


@pytest.fixture
def night(tmp_path, monkeypatch):
    """One backup, then one pipeline: the staged rows, and the bucket they point into."""
    monkeypatch.setenv("USA_WA_PIPELINE_DB", str(tmp_path / "pipeline.duckdb"))
    (tmp_path / "work").mkdir()
    receipt = tmp_path / "text.json"
    bucket = FakeBucket("a-text-bucket")
    store = TextStore(tmp_path / "text", BILL_TEXT_SOURCE_SLUG)

    def _night(uploads: int | None = None):
        before = len(bucket.objects)
        upload_text(
            FakeClient(bucket),
            bucket.name,
            tmp_path / "text",
            receipt_path=receipt,
            workdir=tmp_path / "work",
            host="usa-wa",
            out_of_time=lambda: uploads is not None and len(bucket.objects) - before >= uploads,
        )
        assert text_receipt.adopt(receipt, text_receipt.kept_path()).outcome == "ok"
        return version_rows(store, text_receipt.kept_receipt())

    return store, bucket, _night


def _resolves(bucket: FakeBucket, row: dict) -> bool:
    body = bucket.objects.get(row["raw_uri"].removeprefix(f"gs://{bucket.name}/"))
    return body is not None and hashlib.sha256(body).hexdigest() == row["raw_sha256"]


def test_every_address_staged_resolves_to_its_bytes(night) -> None:
    store, bucket, run = night
    _harvest(store, "20261223T084700-aaaaaa", {"1": b"one", "2": b"\xff two"})
    rows = run()
    assert len(rows) == 2
    assert all(_resolves(bucket, row) for row in rows)


def test_a_night_that_ran_out_of_time_gives_no_address_to_what_was_left(night) -> None:
    store, bucket, run = night
    _harvest(store, "20261223T084700-aaaaaa", {"1": b"one"})
    _harvest(store, "20261224T084700-bbbbbb", {"2": b"two", "3": b"three"})
    first = {r["document_name"]: r["raw_uri"] for r in run(uploads=3)}
    assert [name for name, uri in first.items() if uri] == ["1"]
    assert all(_resolves(bucket, row) for row in run())
