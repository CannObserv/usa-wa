"""The published datasets' part of the nightly backup (#670): upload, proof, receipt and
read-back."""

from __future__ import annotations

import hashlib
import json
import shutil

import duckdb
import pytest
from backup_fakes import publish_version
from gcs_fakes import FakeBlob, FakeBucket, FakeClient

from clearinghouse_core.receipt import read_receipt
from usa_wa_api.backup.dataset_mirror import (
    fetch_version,
    list_versions,
    upload_datasets,
)
from usa_wa_api.backup.gcs import BackupError
from usa_wa_pipeline.publish import ContractRelease, PublishedDataset, publish

BUCKET = "a-backup-bucket"
V1 = "v20261201T080500Z-aaaaaa"
V2 = "v20261202T080500Z-bbbbbb"
V3 = "v20261203T080500Z-cccccc"


def sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def object_key(name: str, body: bytes) -> str:
    return f"datasets/{name}/objects/{sha(body)[:2]}/{sha(body)}"


def manifest_key(name: str, version: str) -> str:
    return f"datasets/{name}/versions/{version}.json"


@pytest.fixture
def bucket() -> FakeBucket:
    return FakeBucket(BUCKET)


@pytest.fixture
def root(tmp_path):
    return tmp_path / "datasets"


@pytest.fixture
def receipt_path(tmp_path):
    (tmp_path / "receipts").mkdir()
    return tmp_path / "receipts" / "datasets.json"


@pytest.fixture
def upload(root, bucket, receipt_path):
    """One pass over ``root``, with time for ``uploads`` of them (all, by default)."""

    def _upload(uploads: int | None = None, **overrides):
        before = len(bucket.objects)
        kwargs = {
            "receipt_path": receipt_path,
            "host": "usa-wa",
            "out_of_time": lambda: uploads is not None and len(bucket.objects) - before >= uploads,
        } | overrides
        client = overrides.pop("client", None) or FakeClient(bucket)
        kwargs.pop("client", None)
        return upload_datasets(client, BUCKET, root, **kwargs)

    return _upload


@pytest.fixture
def confirmed(receipt_path):
    """What the receipt names: dataset → its versions."""

    def _confirmed() -> dict[str, list[str]]:
        runs = read_receipt(receipt_path).runs
        assert all(missing == [] for by_run in runs.values() for missing in by_run.values())
        return {name: sorted(by_run) for name, by_run in runs.items()}

    return _confirmed


class TestUpload:
    def test_files_go_up_by_their_hash_and_the_manifest_byte_for_byte(
        self, root, bucket, upload, confirmed
    ) -> None:
        version = publish_version(root, "persons", V1, {"data.csv": b"id\n1\n"})
        result = upload()
        manifest = (version / "datapackage.json").read_bytes()
        assert bucket.objects == {
            object_key("persons", b"id\n1\n"): b"id\n1\n",
            manifest_key("persons", V1): manifest,
        }
        assert (result.versions, result.local, result.uploaded, result.left) == (1, 2, 2, 0)
        assert (result.confirmed_versions, result.confirmed_objects) == (1, 1)
        assert confirmed() == {"persons": [V1]}

    def test_every_object_is_created_in_archive_with_its_hash(self, root, bucket, upload) -> None:
        publish_version(root, "persons", V1, {"data.csv": b"id\n1\n"})
        upload()
        assert set(bucket.storage_classes.values()) == {"ARCHIVE"}
        assert set(bucket.preconditions) == {0}
        assert bucket.metadata[object_key("persons", b"id\n1\n")] == {
            "source_host": "usa-wa",
            "sha256": sha(b"id\n1\n"),
        }

    def test_a_file_two_versions_share_is_one_object(self, root, bucket, upload, confirmed) -> None:
        publish_version(root, "bills", V1, {"data-2023-24.csv": b"old\n", "data-2025-26.csv": b"a"})
        publish_version(
            root,
            "bills",
            V2,
            {"data-2023-24.csv": b"old\n", "data-2025-26.csv": b"b"},
            linked_from=V1,
        )
        result = upload()
        assert result.uploaded == 5  # three distinct files, two manifests
        assert confirmed() == {"bills": [V1, V2]}

    def test_oldest_version_first_its_files_then_its_manifest(self, root, bucket, upload) -> None:
        publish_version(root, "bills", V2, {"data.csv": b"two"})
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        upload()
        assert list(bucket.objects) == [
            object_key("persons", b"one"),
            manifest_key("persons", V1),
            object_key("bills", b"two"),
            manifest_key("bills", V2),
        ]

    def test_a_second_pass_sends_only_what_is_new(self, root, upload, confirmed) -> None:
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        upload()
        publish_version(root, "persons", V2, {"data.csv": b"two"})
        result = upload()
        assert (result.present, result.uploaded) == (2, 2)
        assert confirmed() == {"persons": [V1, V2]}

    def test_a_delisted_dataset_goes_up_too(self, root, upload, confirmed) -> None:
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        publish_version(root, "pm_anchors", V1, {"data.csv": b"old"}, listed=False)
        upload()
        assert confirmed() == {"persons": [V1], "pm_anchors": [V1]}

    def test_a_version_only_the_bucket_holds_is_counted_and_not_named(
        self, root, upload, confirmed
    ) -> None:
        """The receipt answers for this host's versions: it is what a delete here goes by."""
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        publish_version(root, "persons", V2, {"data.csv": b"two"})
        upload()
        shutil.rmtree(root / "persons" / V1)
        result = upload()
        assert result.remote_only == 2
        assert confirmed() == {"persons": [V2]}

    def test_no_catalog_is_an_error(self, root, upload) -> None:
        publish_version(root, "persons", V1, {"data.csv": b"one"}, listed=False)
        with pytest.raises(BackupError, match=r"catalog\.json"):
            upload()


class TestWhatIsNotAVersion:
    def test_a_publish_in_progress_is_passed_over(self, root, bucket, upload) -> None:
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        (root / ".tmp-persons-0a1b2c3d").mkdir()
        (root / ".tmp-persons-0a1b2c3d" / "data.csv").write_bytes(b"half")
        (root / ".catalog-0a1b2c3d.tmp").write_text("{")
        result = upload()
        assert result.unrecognized == []
        assert len(bucket.objects) == 2

    def test_a_version_newer_than_the_catalogs_is_counted_and_not_sent(
        self, root, bucket, upload, confirmed
    ) -> None:
        """A crash between the rename and the catalog flip, or a publish in progress."""
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        publish_version(root, "persons", V2, {"data.csv": b"two"}, listed=False)
        result = upload()
        assert result.uncatalogued == [f"persons/{V2}"]
        assert result.left == 0
        assert len(bucket.objects) == 2
        assert confirmed() == {"persons": [V1]}

    def test_a_new_datasets_first_version_waits_for_the_catalog_too(
        self, root, bucket, upload, confirmed
    ) -> None:
        """No entry to compare with, as a delisted dataset has none: what tells them apart is
        that this one is newer than the catalog itself."""
        publish_version(root, "pm_anchors", V1, {"data.csv": b"old"}, listed=False)
        publish_version(root, "persons", V2, {"data.csv": b"two"})
        publish_version(root, "statutes", V3, {"data.csv": b"new"}, listed=False)
        result = upload()
        assert result.uncatalogued == [f"statutes/{V3}"]
        assert confirmed() == {"persons": [V2], "pm_anchors": [V1]}

    @pytest.mark.parametrize(
        "stray", ["notes.txt", "persons/notes.txt", "persons/v1/data.csv", "Bad-Name/x/y"]
    )
    def test_anything_else_is_named_and_never_sent(self, root, bucket, upload, stray) -> None:
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        (root / stray).parent.mkdir(parents=True, exist_ok=True)
        (root / stray).write_text("x")
        result = upload()
        assert len(result.unrecognized) == 1
        assert stray.startswith(result.unrecognized[0])
        assert len(bucket.objects) == 2

    def test_a_link_is_never_followed(self, tmp_path, root, bucket, upload) -> None:
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        secret = publish_version(tmp_path / "elsewhere", "persons", V2, {"data.csv": b"secret"})
        (root / "persons" / V2).symlink_to(secret)
        assert upload().unrecognized == [f"persons/{V2}"]
        assert len(bucket.objects) == 2


class TestADamagedVersion:
    @pytest.fixture
    def two(self, root):
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        return publish_version(root, "persons", V2, {"data.csv": b"two"})

    def test_a_damaged_file_holds_back_only_its_version(
        self, two, bucket, upload, confirmed
    ) -> None:
        (two / "data.csv").write_bytes(b"tampered")
        result = upload()
        assert result.refused == [f"persons/{V2}/data.csv"]
        assert result.left == 0
        assert confirmed() == {"persons": [V1]}
        assert set(bucket.objects) == {
            object_key("persons", b"one"),
            manifest_key("persons", V1),
        }

    def test_a_missing_file_does_too(self, two, upload, confirmed) -> None:
        (two / "data.csv").unlink()
        assert upload().refused == [f"persons/{V2}/data.csv"]
        assert confirmed() == {"persons": [V1]}

    def test_so_does_one_swapped_for_a_link(self, tmp_path, two, upload, confirmed) -> None:
        (tmp_path / "same").write_bytes(b"two")
        (two / "data.csv").unlink()
        (two / "data.csv").symlink_to(tmp_path / "same")
        assert upload().refused == [f"persons/{V2}/data.csv"]
        assert confirmed() == {"persons": [V1]}

    def test_a_file_the_manifest_does_not_name_holds_the_version_back(
        self, two, upload, confirmed
    ) -> None:
        """A delete by the receipt would lose it."""
        (two / "extra.csv").write_bytes(b"x")
        assert upload().refused == [f"persons/{V2}/extra.csv"]
        assert confirmed() == {"persons": [V1]}

    @pytest.mark.parametrize(
        "damage",
        [
            lambda m: "not json",
            lambda m: "[]",
            lambda m: json.dumps(m | {"name": "bills"}),
            lambda m: json.dumps(m | {"version": V3}),
            lambda m: json.dumps(m | {"generated_at": None}),
            lambda m: json.dumps(m | {"resources": []}),
            lambda m: json.dumps(
                m | {"resources": [{"path": "../x", "hash": "sha256:" + "0" * 64}]}
            ),
            lambda m: json.dumps(m | {"resources": [{"path": "data.csv", "hash": "sha256:beef"}]}),
        ],
    )
    def test_a_damaged_manifest_is_refused(self, two, upload, confirmed, damage) -> None:
        manifest = two / "datapackage.json"
        manifest.write_text(damage(json.loads(manifest.read_text())))
        assert upload().refused == [f"persons/{V2}/datapackage.json"]
        assert confirmed() == {"persons": [V1]}

    def test_local_damage_after_the_upload_withdraws_the_confirmation(
        self, two, upload, confirmed
    ) -> None:
        upload()
        assert confirmed() == {"persons": [V1, V2]}
        (two / "data.csv").write_bytes(b"rot")
        assert upload().refused == [f"persons/{V2}/data.csv"]
        assert confirmed() == {"persons": [V1]}


class TestTheProof:
    def test_a_name_in_the_bucket_with_other_bytes_confirms_nothing(
        self, root, bucket, upload, confirmed
    ) -> None:
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        bucket.put(object_key("persons", b"one"), b"something else", {"sha256": sha(b"one")})
        result = upload()
        assert result.conflicts == [object_key("persons", b"one")]
        assert result.left == 0
        assert confirmed() == {}
        assert bucket.objects[object_key("persons", b"one")] == b"something else"

    def test_an_upload_is_confirmed_by_the_listing_after_it(
        self, root, bucket, upload, confirmed, monkeypatch
    ) -> None:
        """Bytes that changed on the way: the upload succeeds and the listing disagrees."""
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        real = FakeBucket.put
        monkeypatch.setattr(
            FakeBucket,
            "put",
            lambda self, name, body, *a: real(self, name, body.replace(b"one", b"0ne"), *a),
        )
        result = upload()
        assert result.conflicts == [object_key("persons", b"one")]
        assert confirmed() == {}

    def test_the_receipt_says_what_was_there_before_the_uploads_began(
        self, root, bucket, upload, confirmed, monkeypatch
    ) -> None:
        """A run killed mid-upload leaves a true receipt behind."""
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        upload()
        publish_version(root, "persons", V2, {"data.csv": b"two"})
        seen = []
        real = FakeBlob.upload_from_filename

        def watched(blob, *args, **kwargs):
            seen.append(confirmed())
            return real(blob, *args, **kwargs)

        monkeypatch.setattr(FakeBlob, "upload_from_filename", watched)
        upload()
        assert seen[0] == {"persons": [V1]}


class TestStopping:
    def test_what_is_left_waits_for_the_next_night(self, root, upload, confirmed) -> None:
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        publish_version(root, "persons", V2, {"data.csv": b"two"})
        result = upload(uploads=3)
        assert (result.uploaded, result.left) == (3, 1)
        assert confirmed() == {"persons": [V1]}
        result = upload()
        assert (result.uploaded, result.left) == (1, 0)
        assert confirmed() == {"persons": [V1, V2]}

    def test_a_failed_upload_ends_the_pass_and_confirms_what_it_finished(
        self, root, upload, confirmed, monkeypatch
    ) -> None:
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        publish_version(root, "persons", V2, {"data.csv": b"two"})
        real = FakeBlob.upload_from_filename

        def down(blob, *args, **kwargs):
            if blob.name == object_key("persons", b"two"):
                raise ConnectionError("reset")
            return real(blob, *args, **kwargs)

        monkeypatch.setattr(FakeBlob, "upload_from_filename", down)
        result = upload()
        assert result.stopped_by == "ConnectionError: reset"
        assert result.left == 2
        assert confirmed() == {"persons": [V1]}

    def test_a_version_deleted_mid_run_is_counted_not_refused(
        self, root, upload, confirmed, monkeypatch
    ) -> None:
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        publish_version(root, "persons", V2, {"data.csv": b"two"})
        real = FakeBlob.upload_from_filename

        def pruned(blob, filename, *args, **kwargs):
            shutil.rmtree(root / "persons" / V2, ignore_errors=True)
            return real(blob, filename, *args, **kwargs)

        monkeypatch.setattr(FakeBlob, "upload_from_filename", pruned)
        result = upload()
        assert (result.vanished, result.refused, result.stopped_by) == (1, [], None)
        assert result.left == 0
        assert confirmed() == {"persons": [V1]}

    def test_a_receipt_that_cannot_be_written_is_reported_and_stops_nothing(
        self, root, bucket, upload, tmp_path
    ) -> None:
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        result = upload(receipt_path=tmp_path / "nowhere" / "datasets.json")
        assert result.receipt_error
        assert len(bucket.objects) == 2

    def test_a_dry_run_plans_and_writes_nothing(self, root, bucket, upload, receipt_path) -> None:
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        result = upload(dry_run=True)
        assert (result.planned, result.uploaded, result.left) == (2, 0, 0)
        assert bucket.objects == {}
        assert not receipt_path.exists()


class TestReadBack:
    @pytest.fixture
    def shipped(self, root, upload):
        """Two versions of a partitioned dataset, uploaded."""
        publish_version(root, "bills", V1, {"data-2023-24.csv": b"old\n", "data-2025-26.csv": b"a"})
        publish_version(
            root,
            "bills",
            V2,
            {"data-2023-24.csv": b"old\n", "data-2025-26.csv": b"b"},
            linked_from=V1,
        )
        upload()

    def test_a_version_comes_back_as_it_was_published(
        self, tmp_path, root, bucket, shipped
    ) -> None:
        result = fetch_version(FakeClient(bucket), BUCKET, f"bills/{V2}", tmp_path / "back")
        there = tmp_path / "back" / "bills" / V2
        here = root / "bills" / V2
        assert {p.name: p.read_bytes() for p in there.iterdir()} == {
            p.name: p.read_bytes() for p in here.iterdir()
        }
        assert (result.path, result.files) == (str(there), 3)

    def test_a_second_version_joins_the_first(self, tmp_path, bucket, shipped) -> None:
        for version in (V1, V2):
            fetch_version(FakeClient(bucket), BUCKET, f"bills/{version}", tmp_path / "back")
        assert sorted(p.name for p in (tmp_path / "back" / "bills").iterdir()) == [V1, V2]

    def test_one_already_there_is_refused(self, tmp_path, bucket, shipped) -> None:
        fetch_version(FakeClient(bucket), BUCKET, f"bills/{V1}", tmp_path / "back")
        with pytest.raises(BackupError, match="already exists"):
            fetch_version(FakeClient(bucket), BUCKET, f"bills/{V1}", tmp_path / "back")

    @pytest.mark.parametrize("which", ["bills", "bills/latest", f"../{V1}", f"a/b/{V1}", f"/{V1}"])
    def test_a_name_that_is_no_version_is_refused(self, tmp_path, bucket, which) -> None:
        with pytest.raises(BackupError, match="NAME/VERSION"):
            fetch_version(FakeClient(bucket), BUCKET, which, tmp_path / "back")

    def test_a_version_the_bucket_lacks_is_named(self, tmp_path, bucket, shipped) -> None:
        with pytest.raises(BackupError, match="not found"):
            fetch_version(FakeClient(bucket), BUCKET, f"bills/{V3}", tmp_path / "back")

    @pytest.mark.parametrize("what", ["object", "manifest"])
    def test_bytes_that_fail_their_proof_leave_nothing_behind(
        self, tmp_path, bucket, shipped, what
    ) -> None:
        key = object_key("bills", b"b") if what == "object" else manifest_key("bills", V2)
        bucket.objects[key] = bucket.objects[key] + b" "
        with pytest.raises(BackupError, match="sha256"):
            fetch_version(FakeClient(bucket), BUCKET, f"bills/{V2}", tmp_path / "back")
        assert not [p for p in (tmp_path / "back").rglob("*") if p.is_file()]

    def test_versions_are_listed_by_dataset_in_order(self, bucket, root, upload, shipped) -> None:
        publish_version(root, "persons", V1, {"data.csv": b"one"})
        upload()
        client = FakeClient(bucket)
        assert list_versions(client, BUCKET, None) == [
            f"bills/{V1}",
            f"bills/{V2}",
            f"persons/{V1}",
        ]
        assert list_versions(client, BUCKET, "persons") == [f"persons/{V1}"]


def test_what_the_real_publisher_writes_goes_up_and_comes_back(
    tmp_path, root, bucket, upload, confirmed
) -> None:
    """The publisher's own tree, not this suite's idea of it: two nights of a partitioned
    dataset, the first partition unchanged and so hard-linked."""
    dataset = PublishedDataset(
        "bills",
        "conformed",
        releases=(ContractRelease("1.0.0", ("biennium", "n"), "test"),),
        partition_by="biennium",
    )
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"nodes": {}}')
    db = tmp_path / "p.duckdb"
    for rows in ("('2023-24', 1), ('2025-26', 1)", "('2023-24', 1), ('2025-26', 2)"):
        con = duckdb.connect(str(db))
        con.execute(
            f"create or replace table bills as select * from (values {rows}) t(biennium, n)"
        )
        con.close()
        publish(db, root, manifest, datasets=[dataset])
    versions = sorted(p.name for p in (root / "bills").iterdir())
    result = upload()
    assert result.uploaded == 5
    assert (result.refused, result.unrecognized, result.uncatalogued) == ([], [], [])
    assert confirmed() == {"bills": versions}
    fetch_version(FakeClient(bucket), BUCKET, f"bills/{versions[0]}", tmp_path / "back")
    for path in (root / "bills" / versions[0]).iterdir():
        assert (tmp_path / "back" / "bills" / versions[0] / path.name).read_bytes() == (
            path.read_bytes()
        )
