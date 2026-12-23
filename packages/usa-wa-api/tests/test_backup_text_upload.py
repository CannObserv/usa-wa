"""The text store's part of the nightly backup (#748): the upload, and its receipt."""

from __future__ import annotations

import gzip
import hashlib
import json

import pytest
from backup_fakes import harvest_text
from gcs_fakes import FakeBlob, FakeBucket, FakeClient
from google.api_core.exceptions import ServiceUnavailable

from clearinghouse_core.receipt import read_receipt
from usa_wa_api.backup import text_upload
from usa_wa_api.backup.text_upload import upload_text

BUCKET = "a-text-bucket"
SOURCE = "usa_wa_bill_text"
R1, R2 = "20261223T084700-aaaaaa", "20261224T084700-bbbbbb"


def sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def object_key(body: bytes) -> str:
    return f"text/{SOURCE}/objects/{sha(body)[:2]}/{sha(body)}"


def manifest_key(run_id: str) -> str:
    return f"text/{SOURCE}/runs/{run_id}.json"


@pytest.fixture
def bucket() -> FakeBucket:
    return FakeBucket(BUCKET)


@pytest.fixture
def root(tmp_path):
    return tmp_path / "text"


@pytest.fixture
def receipt_path(tmp_path):
    (tmp_path / "receipts").mkdir()
    return tmp_path / "receipts" / "text.json"


@pytest.fixture
def upload(tmp_path, root, bucket, receipt_path):
    """One pass over ``root``, with time for ``uploads`` of them (all, by default)."""

    def _upload(uploads: int | None = None, **overrides):
        (tmp_path / "work").mkdir(exist_ok=True)
        before = len(bucket.objects)
        kwargs = {
            "receipt_path": receipt_path,
            "workdir": tmp_path / "work",
            "host": "usa-wa",
            "out_of_time": lambda: uploads is not None and len(bucket.objects) - before >= uploads,
        } | overrides
        return upload_text(FakeClient(bucket), BUCKET, root, **kwargs)

    return _upload


class TestUpload:
    def test_objects_go_up_uncompressed_under_the_name_of_their_bytes(
        self, root, bucket, upload
    ) -> None:
        store = harvest_text(root, {"a": b"<html>one", "b": b"\xff not utf-8"}, run_id=R1)
        result = upload()
        assert bucket.objects == {
            object_key(b"<html>one"): b"<html>one",
            object_key(b"\xff not utf-8"): b"\xff not utf-8",
            manifest_key(R1): store.manifest_paths()[0].read_bytes(),
        }
        assert (result.local, result.uploaded, result.left) == (3, 3, 0)
        assert bucket.metadata[object_key(b"<html>one")] == {
            "source_host": "usa-wa",
            "sha256": sha(b"<html>one"),
        }
        assert set(bucket.preconditions) == {0}

    def test_run_by_run_oldest_first_each_manifest_after_its_objects(
        self, root, bucket, upload
    ) -> None:
        harvest_text(root, {"c": b"new"}, run_id=R2)
        harvest_text(root, {"a": b"one", "b": b"two"}, run_id=R1)
        upload()
        order = list(bucket.objects)
        assert set(order[:2]) == {object_key(b"one"), object_key(b"two")}
        assert order[2:] == [manifest_key(R1), object_key(b"new"), manifest_key(R2)]

    def test_a_second_pass_sends_only_what_is_new(self, root, upload) -> None:
        harvest_text(root, {"a": b"one"}, run_id=R1)
        upload()
        harvest_text(root, {"a": b"one", "b": b"two"}, run_id=R2)
        result = upload()
        assert (result.present, result.uploaded) == (2, 2)

    def test_text_no_closed_run_names_goes_up_last(self, root, bucket, upload) -> None:
        """A crashed harvest leaves its objects without a manifest. They may be the only
        copy of a text the publisher has since replaced."""
        store = harvest_text(root, {"a": b"one"}, run_id=R1)
        store.put_object(b"orphan")
        upload()
        assert list(bucket.objects)[-1] == object_key(b"orphan")

    def test_a_file_outside_the_layout_is_named_and_never_sent(self, root, bucket, upload) -> None:
        store = harvest_text(root, {"a": b"one"}, run_id=R1)
        bare = store.objects_dir / "ab" / ("ab" * 32)  # no .gz: raw's spelling, not this store's
        bare.parent.mkdir(exist_ok=True)
        bare.write_bytes(b"x")
        result = upload()
        assert result.unrecognized == [f"{SOURCE}/objects/ab/{'ab' * 32}"]
        assert len(bucket.objects) == 2

    def test_what_only_the_bucket_holds_is_counted_and_left_alone(
        self, root, bucket, upload
    ) -> None:
        harvest_text(root, {"a": b"one"}, run_id=R1)
        bucket.put(manifest_key("20260101T000000-gone00"), b"{}")
        bucket.put("probe/20261223T051945Z", b"probe")
        result = upload()
        assert result.remote_only == 1

    def test_nothing_is_left_in_the_work_directory(self, tmp_path, root, upload) -> None:
        harvest_text(root, {"a": b"one"}, run_id=R1)
        upload()
        assert list((tmp_path / "work").iterdir()) == []


class TestTimeBudget:
    def test_what_is_left_waits_for_the_next_night(
        self, root, bucket, upload, receipt_path
    ) -> None:
        harvest_text(root, {"a": b"one"}, run_id=R1)
        harvest_text(root, {"b": b"two", "c": b"three"}, run_id=R2)
        result = upload(uploads=3)
        assert (result.uploaded, result.left) == (3, 2)
        assert read_receipt(receipt_path).runs == {SOURCE: {R1: []}}
        result = upload()
        assert (result.uploaded, result.left) == (2, 0)
        assert read_receipt(receipt_path).runs == {SOURCE: {R1: [], R2: []}}


class TestABadObject:
    def damage(self, root, stored: bytes) -> None:
        store = harvest_text(root, {"a": b"one", "b": b"two"}, run_id=R1)
        store.object_path(sha(b"one")).write_bytes(stored)

    @pytest.mark.parametrize("stored", [gzip.compress(b"tampered"), b"not gzip", b""])
    def test_it_is_refused_and_holds_back_only_itself(
        self, root, bucket, upload, receipt_path, stored
    ) -> None:
        self.damage(root, stored)
        result = upload()
        assert result.refused == [object_key(b"one")]
        assert result.left == 0
        assert set(bucket.objects) == {object_key(b"two"), manifest_key(R1)}
        receipt = read_receipt(receipt_path)
        assert receipt.runs == {SOURCE: {R1: [sha(b"one")]}}
        assert receipt.objects == 1

    def test_one_a_run_names_but_the_store_lacks_is_refused_too(
        self, root, upload, receipt_path
    ) -> None:
        store = harvest_text(root, {"a": b"one", "b": b"two"}, run_id=R1)
        store.object_path(sha(b"one")).unlink()
        assert upload().refused == [object_key(b"one")]
        assert read_receipt(receipt_path).runs == {SOURCE: {R1: [sha(b"one")]}}

    def test_two_runs_naming_it_report_it_once(self, root, upload) -> None:
        self.damage(root, b"")
        harvest_text(root, {"b": b"two"}, run_id=R2)
        manifest = root / SOURCE / "runs" / f"{R2}.json"
        document = json.loads(manifest.read_text())
        document["entries"][0]["sha256"] = sha(b"one")
        manifest.write_text(json.dumps(document))
        assert upload().refused == [object_key(b"one")]

    def test_its_repair_goes_up_and_clears_the_receipt(self, root, upload, receipt_path) -> None:
        self.damage(root, b"not gzip")
        upload()
        store = harvest_text(root, {}, run_id=R2)
        store.object_path(sha(b"one")).unlink()
        store.put_object(b"one")
        assert upload().refused == []
        assert read_receipt(receipt_path).runs == {SOURCE: {R1: [], R2: []}}

    def test_an_object_the_bucket_holds_is_confirmed_whatever_the_local_copy(
        self, root, upload, receipt_path
    ) -> None:
        """Its bytes were checked when they went up. The local damage is the weekly
        integrity sweep's finding."""
        store = harvest_text(root, {"a": b"one"}, run_id=R1)
        upload()
        store.object_path(sha(b"one")).write_bytes(b"")
        assert upload().refused == []
        assert read_receipt(receipt_path).runs == {SOURCE: {R1: []}}

    @pytest.mark.parametrize("text", ["{", "[]", '{"entries": [{}]}', '{"entries": 5}'])
    def test_a_damaged_manifest_is_refused_and_holds_back_only_its_run(
        self, root, bucket, upload, receipt_path, text
    ) -> None:
        harvest_text(root, {"a": b"one"}, run_id=R1)
        harvest_text(root, {"b": b"two"}, run_id=R2)
        (root / SOURCE / "runs" / f"{R1}.json").write_text(text)
        result = upload()
        assert result.refused == [manifest_key(R1)]
        assert manifest_key(R1) not in bucket.objects
        assert read_receipt(receipt_path).runs == {SOURCE: {R2: []}}

    def test_a_damaged_manifest_the_bucket_holds_keeps_its_run_confirmed(
        self, root, upload, receipt_path
    ) -> None:
        """The bucket's copy says what the run named. The damage is still reported."""
        harvest_text(root, {"a": b"one"}, run_id=R1)
        upload()
        (root / SOURCE / "runs" / f"{R1}.json").write_text("{")
        assert upload().refused == [manifest_key(R1)]
        assert read_receipt(receipt_path).runs == {SOURCE: {R1: []}}

    @pytest.mark.parametrize("theirs", [b"{", None])
    def test_a_manifest_damaged_here_and_unreadable_there_stops_nothing(
        self, root, bucket, upload, receipt_path, monkeypatch, theirs
    ) -> None:
        harvest_text(root, {"a": b"one"}, run_id=R1)
        upload()
        (root / SOURCE / "runs" / f"{R1}.json").write_text("{")
        if theirs is None:

            def down(*_a, **_k):
                raise ServiceUnavailable("503")

            monkeypatch.setattr(FakeBlob, "download_to_file", down)
        else:
            bucket.objects[manifest_key(R1)] = theirs
        harvest_text(root, {"b": b"two"}, run_id=R2)
        assert upload().refused == [manifest_key(R1)]
        assert read_receipt(receipt_path).runs == {SOURCE: {R2: []}}

    def test_a_manifest_that_changes_during_the_pass_is_refused(
        self, root, bucket, upload, monkeypatch
    ) -> None:
        """The bucket keeps the first copy it gets, so a damaged one could never be put right."""
        harvest_text(root, {"a": b"one"}, run_id=R1)
        real = FakeBlob.upload_from_filename

        def damaged_meanwhile(blob, *args, **kwargs):
            (root / SOURCE / "runs" / f"{R1}.json").write_text("{")
            return real(blob, *args, **kwargs)

        monkeypatch.setattr(FakeBlob, "upload_from_filename", damaged_meanwhile)
        assert upload().refused == [manifest_key(R1)]
        assert set(bucket.objects) == {object_key(b"one")}

    def test_it_is_named_on_a_night_an_upload_fails_too(
        self, root, bucket, upload, receipt_path, monkeypatch
    ) -> None:
        self.damage(root, b"not gzip")
        harvest_text(root, {"c": b"three"}, run_id=R2)
        real = FakeBlob.upload_from_filename

        def fails_on_the_second_run(blob, *args, **kwargs):
            if blob.name == object_key(b"three"):
                raise ServiceUnavailable("503")
            return real(blob, *args, **kwargs)

        monkeypatch.setattr(FakeBlob, "upload_from_filename", fails_on_the_second_run)
        result = upload()
        assert result.stopped_by
        assert result.refused == [object_key(b"one")]
        assert (result.uploaded, result.left) == (2, 2)


class TestReceipt:
    def test_it_is_written_from_the_listing_before_the_first_upload(
        self, root, bucket, upload, receipt_path, monkeypatch
    ) -> None:
        """A pass that dies at once still confirms what the bucket already held."""
        harvest_text(root, {"a": b"one"}, run_id=R1)
        upload()
        receipt_path.unlink()
        harvest_text(root, {"b": b"two"}, run_id=R2)

        def down(*_a, **_k):
            raise ServiceUnavailable("503")

        monkeypatch.setattr(FakeBlob, "upload_from_filename", down)
        assert upload().stopped_by == "ServiceUnavailable: 503 503"
        assert read_receipt(receipt_path).runs == {SOURCE: {R1: []}}

    def test_a_pass_that_dies_midway_confirms_the_runs_it_finished(
        self, root, upload, receipt_path, monkeypatch
    ) -> None:
        harvest_text(root, {"a": b"one"}, run_id=R1)
        harvest_text(root, {"b": b"two"}, run_id=R2)
        real = FakeBlob.upload_from_filename

        def fails_on_the_second_run(blob, *args, **kwargs):
            if blob.name == object_key(b"two"):
                raise ServiceUnavailable("503")
            return real(blob, *args, **kwargs)

        monkeypatch.setattr(FakeBlob, "upload_from_filename", fails_on_the_second_run)
        assert upload().stopped_by == "ServiceUnavailable: 503 503"
        assert read_receipt(receipt_path).runs == {SOURCE: {R1: []}}

    def test_it_names_the_bucket_the_time_and_the_distinct_objects(
        self, root, upload, receipt_path
    ) -> None:
        harvest_text(root, {"a": b"same", "b": b"same"}, run_id=R1)
        harvest_text(root, {"a": b"same", "c": b"two", "d": None}, run_id=R2)
        upload()
        receipt = read_receipt(receipt_path)
        assert receipt.bucket == BUCKET
        assert receipt.objects == 2
        assert receipt.written_at.endswith("Z")

    def test_a_rebuilt_host_gets_a_full_one_from_its_first_pass(
        self, root, upload, receipt_path
    ) -> None:
        harvest_text(root, {"a": b"one"}, run_id=R1)
        upload()
        receipt_path.unlink()
        result = upload()
        assert result.uploaded == 0
        assert read_receipt(receipt_path).runs == {SOURCE: {R1: []}}

    def test_one_that_cannot_be_written_never_stops_the_upload(
        self, tmp_path, root, bucket, upload
    ) -> None:
        harvest_text(root, {"a": b"one"}, run_id=R1)
        result = upload(receipt_path=tmp_path / "nowhere" / "text.json")
        assert "nowhere" in result.receipt_error
        assert len(bucket.objects) == 2

    def test_a_later_write_that_lands_clears_the_error(self, root, upload, monkeypatch) -> None:
        harvest_text(root, {"a": b"one"}, run_id=R1)
        real, calls = text_upload.write_receipt, []

        def fails_once(path, receipt):
            calls.append(receipt)
            if len(calls) == 1:
                raise OSError("busy")
            real(path, receipt)

        monkeypatch.setattr(text_upload, "write_receipt", fails_once)
        assert upload().receipt_error is None


class TestDryRun:
    def test_it_plans_and_writes_nothing(self, root, bucket, upload, receipt_path) -> None:
        harvest_text(root, {"a": b"one"}, run_id=R1)
        result = upload(dry_run=True)
        assert (result.planned, result.uploaded, result.left) == (2, 0, 0)
        assert bucket.objects == {}
        assert not receipt_path.exists()

    def test_it_still_says_when_the_receipt_could_not_be_written(
        self, tmp_path, root, upload
    ) -> None:
        harvest_text(root, {"a": b"one"}, run_id=R1)
        result = upload(dry_run=True, receipt_path=tmp_path / "nowhere" / "text.json")
        assert "nowhere" in result.receipt_error
