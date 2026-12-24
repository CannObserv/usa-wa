"""The #434 nightly job: preflight, dump + ship, mirror the raw store, upload the text and
the published datasets."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

import pytest
from backup_fakes import FakeRunner, harvest, harvest_text, publish_version
from gcs_fakes import FakeBlob, FakeBucket, FakeClient

from clearinghouse_core.job import EXIT_CONFIG, EXIT_FAILED, EXIT_OK
from clearinghouse_core.receipt import read_receipt
from usa_wa_api.backup import run as backup_run
from usa_wa_api.backup.gcs import BackupError
from usa_wa_api.backup.run import DatasetsTarget, TextTarget, run_backup

BUCKET = "a-backup-bucket"
TEXT_BUCKET = "a-text-bucket"
TEXT_RUN = "20261223T084700-aaaaaa"
VERSION = "v20261223T080500Z-aaaaaa"
NOW = datetime(2026, 10, 1, 10, 17, 3, tzinfo=UTC)


def backup(tmp_path, bucket: FakeBucket | None = None, **overrides):
    raw_root = tmp_path / "raw"
    if not raw_root.exists():
        harvest(raw_root, "usa_wa_operator", {"m:departed:2020-01-01": b"{}"})
    kwargs = {
        "client": FakeClient(bucket if bucket is not None else FakeBucket()),
        "bucket": BUCKET,
        "prefix": "usa-wa",
        "database": "usa_wa",
        "raw_root": raw_root,
        "workdir": tmp_path / "work",
        "runner": FakeRunner(),
        "host": "usa-wa",
        "now": lambda: NOW,
    } | overrides
    return run_backup(**kwargs)


class TestRunBackup:
    def test_ships_the_dump_and_the_raw_store(self, tmp_path) -> None:
        bucket = FakeBucket()
        counters = backup(tmp_path, bucket)
        key = "db/usa-wa/20261001T101703Z.dump"
        assert counters["db"]["object"] == f"gs://{BUCKET}/{key}"
        assert counters["db"]["outcome"] == "uploaded"
        assert counters["raw"]["uploaded"] == 2
        assert counters["failures"] == []
        assert bucket.metadata[key]["alembic_head"] == "abc123"
        assert json.loads(bucket.metadata[key]["registry_rows"])["registry.entities"] == 3

    def test_a_missing_bucket_fails_before_the_dump(self, tmp_path) -> None:
        runner = FakeRunner()
        with pytest.raises(BackupError, match="not found"):
            backup(tmp_path, client=FakeClient(missing=True), runner=runner)
        assert runner.calls == []

    def test_a_failed_dump_still_mirrors_the_raw_store(self, tmp_path) -> None:
        """Two independent halves: one failing must not cost the night the other."""
        bucket = FakeBucket()
        counters = backup(tmp_path, bucket, runner=FakeRunner(fail="pg_dump"))
        assert counters["failures"] == ["db: pg_dump exited 1: pg_dump: boom"]
        assert counters["raw"]["uploaded"] == 2
        assert not any(name.startswith("db/") for name in bucket.objects)

    def test_an_unexpected_error_keeps_its_traceback(self, tmp_path, caplog) -> None:
        """A programming error in one half is a one-line failure in the email — and a
        traceback in the journal, or nobody can debug it."""

        def broken(argv, **kwargs):
            raise TypeError("unexpected keyword")

        with caplog.at_level("ERROR", logger="usa_wa_api.backup.run"):
            counters = backup(tmp_path, runner=broken)
        assert counters["failures"] == ["db: TypeError: unexpected keyword"]
        [record] = [r for r in caplog.records if r.exc_info]
        assert record.exc_info[0] is TypeError

    def test_an_expected_failure_logs_no_traceback(self, tmp_path, caplog) -> None:
        with caplog.at_level("ERROR", logger="usa_wa_api.backup.run"):
            backup(tmp_path, runner=FakeRunner(fail="pg_dump"))
        assert not [r for r in caplog.records if r.exc_info]

    def test_a_corrupted_raw_object_is_a_failure(self, tmp_path) -> None:
        store = harvest(tmp_path / "raw", "usa_wa_sos", {"r": b"one"})
        store.object_path(hashlib.sha256(b"one").hexdigest()).write_bytes(b"tampered")
        counters = backup(tmp_path)
        assert counters["db"]["outcome"] == "uploaded"
        assert len(counters["failures"]) == 1
        assert counters["failures"][0].startswith("raw: 1 object(s) no longer hash")

    def test_a_file_outside_the_layout_fails_the_run(self, tmp_path) -> None:
        store = harvest(tmp_path / "raw", "usa_wa_sos", {"r": b"one"})
        (store.source_dir / "notes.txt").write_text("x")
        counters = backup(tmp_path)
        assert counters["raw"]["unrecognized"] == 1
        assert counters["failures"] == [
            "raw: 1 file(s) outside the mirrored layout, not shipped: usa_wa_sos/notes.txt "
            "— teach usa_wa_api.backup.raw_mirror the layout, or move them out of the store"
        ]

    def test_an_absent_raw_store_is_a_failure_not_an_empty_success(self, tmp_path) -> None:
        """A moved store or a renamed USA_WA_RAW_ROOT reads as zero files; the
        integrity sweep exits 4 on the same state for the same reason."""
        counters = backup(tmp_path, raw_root=tmp_path / "nowhere")
        assert counters["failures"] == [f"raw: no raw store at {tmp_path / 'nowhere'}"]

    def test_an_empty_raw_store_is_a_failure(self, tmp_path) -> None:
        (tmp_path / "empty").mkdir()
        counters = backup(tmp_path, raw_root=tmp_path / "empty")
        assert counters["failures"] == [f"raw: the store at {tmp_path / 'empty'} holds nothing"]

    def test_dry_run_dumps_and_verifies_but_ships_nothing(self, tmp_path) -> None:
        bucket = FakeBucket()
        counters = backup(tmp_path, bucket, dry_run=True)
        assert bucket.objects == {}
        assert counters["db"]["outcome"] == "dry-run"
        assert counters["db"]["registry_rows"]["registry.entities"] == 3
        assert counters["raw"]["planned"] == 2


class Clock:
    """A monotonic clock that moves only when told, or by ``step`` at every reading."""

    def __init__(self, step: float = 0) -> None:
        self.at, self.step = 1000.0, step

    def __call__(self) -> float:
        self.at += self.step
        return self.at


class TestTheTextPart:
    """The third part (#748): ``text/`` to its own bucket, last, in its own time."""

    @pytest.fixture
    def text(self, tmp_path):
        """One harvested run, and where it goes."""
        harvest_text(tmp_path / "text", {"a": b"one", "b": b"two"}, run_id=TEXT_RUN)
        (tmp_path / "receipts").mkdir()
        return TextTarget(
            bucket=TEXT_BUCKET,
            root=tmp_path / "text",
            receipt=tmp_path / "receipts" / "text.json",
        )

    def ship(self, tmp_path, text, **overrides):
        main, texts = FakeBucket(), FakeBucket(TEXT_BUCKET)
        kwargs = {"client": FakeClient(main, texts), "text": text} | overrides
        return backup(tmp_path, **kwargs), main, texts

    def test_it_ships_to_its_own_bucket_and_writes_the_receipt(self, tmp_path, text) -> None:
        counters, main, texts = self.ship(tmp_path, text)
        assert counters["failures"] == []
        assert counters["text"]["uploaded"] == 3
        assert counters["text"]["left"] == 0
        assert not any(name.startswith("text/") for name in main.objects)
        assert all(name.startswith("text/") for name in texts.objects)
        assert read_receipt(text.receipt).bucket == TEXT_BUCKET

    def test_without_a_bucket_it_is_skipped_with_a_warning(self, tmp_path, caplog) -> None:
        with caplog.at_level("WARNING", logger="usa_wa_api.backup.run"):
            counters = backup(tmp_path)
        assert counters["failures"] == []
        assert counters["text"] == {"skipped": "USA_WA_TEXT_BUCKET not set"}
        assert "backup_text_unconfigured" in [r.message for r in caplog.records]

    def test_a_missing_bucket_costs_only_this_part(self, tmp_path, text) -> None:
        class NoTextBucket(FakeClient):
            def list_blobs(self, name, **kwargs):
                if name == TEXT_BUCKET:
                    return FakeClient(FakeBucket(TEXT_BUCKET), missing=True).list_blobs(name)
                return super().list_blobs(name, **kwargs)

        counters, _, _ = self.ship(tmp_path, text, client=NoTextBucket())
        assert counters["db"]["outcome"] == "uploaded"
        assert counters["raw"]["uploaded"] == 2
        [failure] = counters["failures"]
        assert failure.startswith(f"text: bucket {TEXT_BUCKET!r} not found")

    def test_failed_first_parts_never_stop_it(self, tmp_path, text) -> None:
        counters, _, texts = self.ship(
            tmp_path, text, runner=FakeRunner(fail="pg_dump"), raw_root=tmp_path / "nowhere"
        )
        assert [f.partition(":")[0] for f in counters["failures"]] == ["db", "raw"]
        assert len(texts.objects) == 3

    @pytest.mark.parametrize("make", [False, True])
    def test_an_absent_or_empty_store_is_a_failure(self, tmp_path, text, make) -> None:
        root = tmp_path / "elsewhere"
        if make:
            root.mkdir()
        text = TextTarget(bucket=TEXT_BUCKET, root=root, receipt=text.receipt)
        counters, _, _ = self.ship(tmp_path, text)
        said = "holds nothing" if make else "no text store"
        [failure] = counters["failures"]
        assert failure.startswith("text: ") and said in failure and str(root) in failure

    def test_a_refused_object_is_a_failure_that_names_it(self, tmp_path, text) -> None:
        digest = hashlib.sha256(b"one").hexdigest()
        path = tmp_path / "text" / "usa_wa_bill_text" / "objects" / digest[:2] / f"{digest}.gz"
        path.write_bytes(b"damaged")
        counters, _, texts = self.ship(tmp_path, text)
        assert counters["text"]["refused"] == 1
        [failure] = counters["failures"]
        assert failure.startswith("text: 1 file(s) damaged or missing here: ")
        assert digest in failure
        assert len(texts.objects) == 2

    def test_a_file_outside_the_layout_is_a_failure(self, tmp_path, text) -> None:
        (tmp_path / "text" / "stray.json").write_text("{}")
        counters, _, _ = self.ship(tmp_path, text)
        [failure] = counters["failures"]
        assert "outside the mirrored layout" in failure and "stray.json" in failure

    def test_a_receipt_that_cannot_be_written_is_a_failure(self, tmp_path, text) -> None:
        lost = TextTarget(
            bucket=TEXT_BUCKET, root=text.root, receipt=tmp_path / "nowhere" / "text.json"
        )
        counters, _, texts = self.ship(tmp_path, lost)
        [failure] = counters["failures"]
        assert failure.startswith("text: the receipt was not written: ")
        assert len(texts.objects) == 3

    def test_an_upload_that_fails_is_a_failure_with_its_traceback(
        self, tmp_path, text, monkeypatch, caplog
    ) -> None:
        def down(*_a, **_k):
            raise ConnectionError("reset")

        real = FakeBlob.upload_from_filename
        monkeypatch.setattr(
            FakeBlob,
            "upload_from_filename",
            lambda blob, *a, **k: (down if blob.name.startswith("text/") else real)(blob, *a, **k),
        )
        with caplog.at_level("ERROR"):
            counters, _, _ = self.ship(tmp_path, text)
        assert counters["failures"] == ["text: the upload stopped: ConnectionError: reset"]
        assert counters["text"]["left"] == 3
        assert [r for r in caplog.records if r.exc_info]

    def test_out_of_time_is_counted_not_failed(self, tmp_path, text) -> None:
        """Each reading of the clock costs 12 minutes: two uploads fit in the 30."""
        counters, _, texts = self.ship(tmp_path, text, clock=Clock(step=12 * 60))
        assert counters["failures"] == []
        assert counters["text"]["left"] == 3 - len(texts.objects) > 0

    def test_slow_earlier_parts_shorten_it_so_the_unit_never_kills_the_run(
        self, tmp_path, text
    ) -> None:
        """A run killed at the unit's hour loses the check-in for a dump that shipped. And a
        night that sends nothing at all says so, or the store would quietly go unshipped."""
        clock = Clock()

        def slow_dump(argv, **kwargs):
            clock.at += 50 * 60 if argv[0] == "pg_dump" else 0
            return FakeRunner()(argv, **kwargs)

        counters, _, texts = self.ship(tmp_path, text, clock=clock, runner=slow_dump)
        assert texts.objects == {}
        assert counters["failures"] == ["text: no time left to ship any of the 3 file(s) waiting"]

    def test_a_dry_run_plans_and_writes_nothing(self, tmp_path, text) -> None:
        counters, _, texts = self.ship(tmp_path, text, dry_run=True)
        assert counters["text"]["planned"] == 3
        assert counters["failures"] == []
        assert texts.objects == {}
        assert not text.receipt.exists()


class TestTheDatasetsPart:
    """The fourth part (#670): ``data/datasets/`` to the backup bucket, after the text."""

    @pytest.fixture
    def datasets(self, tmp_path):
        """One published version, and where its receipt goes."""
        publish_version(tmp_path / "datasets", "persons", VERSION, {"data.csv": b"id\n1\n"})
        (tmp_path / "receipts").mkdir()
        return DatasetsTarget(
            root=tmp_path / "datasets", receipt=tmp_path / "receipts" / "datasets.json"
        )

    def shipped(self, bucket) -> list[str]:
        return [name for name in bucket.objects if name.startswith("datasets/")]

    def test_it_ships_to_the_backup_bucket_and_writes_the_receipt(self, tmp_path, datasets) -> None:
        bucket = FakeBucket()
        counters = backup(tmp_path, bucket, datasets=datasets)
        assert counters["failures"] == []
        assert counters["datasets"]["uploaded"] == 2
        assert counters["datasets"]["confirmed_versions"] == 1
        assert len(self.shipped(bucket)) == 2
        receipt = read_receipt(datasets.receipt)
        assert (receipt.bucket, receipt.runs) == (BUCKET, {"persons": {VERSION: []}})

    def test_without_a_root_it_is_skipped_with_a_warning(self, tmp_path, caplog) -> None:
        with caplog.at_level("WARNING", logger="usa_wa_api.backup.run"):
            counters = backup(tmp_path)
        assert counters["failures"] == []
        assert counters["datasets"] == {"skipped": "USA_WA_DATASETS_ROOT not set"}
        assert "backup_datasets_unconfigured" in [r.message for r in caplog.records]

    def test_it_goes_last(self, tmp_path, datasets) -> None:
        harvest_text(tmp_path / "text", {"a": b"one"}, run_id=TEXT_RUN)
        order = []

        class Watched(FakeClient):
            def list_blobs(self, name, **kwargs):
                order.append((name, kwargs.get("prefix")))
                return super().list_blobs(name, **kwargs)

        counters = backup(
            tmp_path,
            client=Watched(FakeBucket(), FakeBucket(TEXT_BUCKET)),
            datasets=datasets,
            text=TextTarget(TEXT_BUCKET, tmp_path / "text", tmp_path / "receipts" / "text.json"),
        )
        assert counters["failures"] == []
        assert order.index((TEXT_BUCKET, "text/")) < order.index((BUCKET, "datasets/"))

    def test_failed_earlier_parts_never_stop_it(self, tmp_path, datasets) -> None:
        bucket = FakeBucket()
        counters = backup(
            tmp_path,
            bucket,
            datasets=datasets,
            runner=FakeRunner(fail="pg_dump"),
            raw_root=tmp_path / "nowhere",
        )
        assert [f.partition(":")[0] for f in counters["failures"]] == ["db", "raw"]
        assert len(self.shipped(bucket)) == 2

    def test_its_failure_costs_only_itself(self, tmp_path, datasets) -> None:
        (datasets.root / "catalog.json").unlink()
        counters = backup(tmp_path, datasets=datasets)
        assert counters["db"]["outcome"] == "uploaded"
        assert counters["raw"]["uploaded"] == 2
        [failure] = counters["failures"]
        assert failure.startswith("datasets: ") and "catalog.json" in failure

    def test_an_absent_tree_is_a_failure(self, tmp_path, datasets) -> None:
        lost = DatasetsTarget(root=tmp_path / "nowhere", receipt=datasets.receipt)
        counters = backup(tmp_path, datasets=lost)
        assert counters["failures"] == [f"datasets: no published tree at {tmp_path / 'nowhere'}"]

    def test_an_empty_one_too(self, tmp_path, datasets) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()
        (empty / "catalog.json").write_text(
            '{"checked_at": "2026-12-23T08:05:00.000000Z", "datasets": []}'
        )
        counters = backup(tmp_path, datasets=DatasetsTarget(root=empty, receipt=datasets.receipt))
        assert counters["failures"] == [f"datasets: the tree at {empty} holds no version"]

    def test_a_refused_version_is_a_failure_that_names_the_file(self, tmp_path, datasets) -> None:
        (datasets.root / "persons" / VERSION / "data.csv").write_bytes(b"rot")
        counters = backup(tmp_path, datasets=datasets)
        assert counters["datasets"]["refused"] == 1
        [failure] = counters["failures"]
        assert f"persons/{VERSION}/data.csv" in failure and "docs/RECOVERY.md" in failure

    def test_other_bytes_under_the_name_are_a_failure(self, tmp_path, datasets) -> None:
        bucket = FakeBucket()
        key = f"datasets/persons/versions/{VERSION}.json"
        bucket.put(key, b"{}")
        counters = backup(tmp_path, bucket, datasets=datasets)
        assert counters["datasets"]["conflicts"] == 1
        [failure] = counters["failures"]
        assert key in failure and "other bytes" in failure

    def test_a_file_outside_the_layout_is_a_failure(self, tmp_path, datasets) -> None:
        (datasets.root / "stray.json").write_text("{}")
        [failure] = backup(tmp_path, datasets=datasets)["failures"]
        assert "stray.json" in failure

    def test_an_unlisted_version_is_counted_and_logged_not_failed(
        self, tmp_path, datasets, caplog
    ) -> None:
        later = "v20261224T080500Z-bbbbbb"
        publish_version(datasets.root, "persons", later, {"data.csv": b"x"}, listed=False)
        with caplog.at_level("WARNING", logger="usa_wa_api.backup.run"):
            counters = backup(tmp_path, datasets=datasets)
        assert counters["failures"] == []
        assert counters["datasets"]["uncatalogued"] == 1
        [record] = [r for r in caplog.records if r.message == "backup_datasets_uncatalogued"]
        assert record.versions == [f"persons/{later}"]

    def test_a_receipt_that_cannot_be_written_is_a_failure(self, tmp_path, datasets) -> None:
        lost = DatasetsTarget(root=datasets.root, receipt=tmp_path / "nowhere" / "datasets.json")
        [failure] = backup(tmp_path, datasets=lost)["failures"]
        assert failure.startswith("datasets: the receipt was not written: ")

    def test_an_upload_that_fails_is_a_failure(self, tmp_path, datasets, monkeypatch) -> None:
        def down(*_a, **_k):
            raise ConnectionError("reset")

        real = FakeBlob.upload_from_filename
        monkeypatch.setattr(
            FakeBlob,
            "upload_from_filename",
            lambda blob, *a, **k: (down if blob.name.startswith("datasets/") else real)(
                blob, *a, **k
            ),
        )
        counters = backup(tmp_path, datasets=datasets)
        assert counters["failures"] == ["datasets: the upload stopped: ConnectionError: reset"]

    def test_out_of_time_is_counted_not_failed(self, tmp_path, datasets) -> None:
        """Each reading of the clock costs 4 minutes: some of the four fit in the 10."""
        publish_version(datasets.root, "persons", "v20261224T080500Z-bbbbbb", {"data.csv": b"2"})
        bucket = FakeBucket()
        counters = backup(tmp_path, bucket, datasets=datasets, clock=Clock(step=4 * 60))
        assert counters["failures"] == []
        assert counters["datasets"]["left"] == 4 - len(self.shipped(bucket)) > 0

    def test_no_time_for_any_of_it_is_a_failure(self, tmp_path, datasets) -> None:
        clock = Clock()

        def slow_dump(argv, **kwargs):
            clock.at += 50 * 60 if argv[0] == "pg_dump" else 0
            return FakeRunner()(argv, **kwargs)

        bucket = FakeBucket()
        counters = backup(tmp_path, bucket, datasets=datasets, clock=clock, runner=slow_dump)
        assert self.shipped(bucket) == []
        assert counters["failures"] == [
            "datasets: no time left to ship any of the 2 file(s) waiting"
        ]

    def test_a_dry_run_plans_and_writes_nothing(self, tmp_path, datasets) -> None:
        bucket = FakeBucket()
        counters = backup(tmp_path, bucket, datasets=datasets, dry_run=True)
        assert counters["datasets"]["planned"] == 2
        assert counters["failures"] == []
        assert bucket.objects == {}
        assert not datasets.receipt.exists()


class CheckIns:
    """Stands in for :func:`usa_wa_api.backup.checkin.post_checkin`, which has its own
    tests; here only what the job reports, and when."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, status, variables, *, environ) -> bool:
        self.calls.append((status, variables))
        return True


@pytest.fixture
def checkins() -> CheckIns:
    return CheckIns()


@pytest.fixture
def wired(tmp_path, monkeypatch, checkins):
    """``main`` with the SDK client and subprocess replaced, the raw root and the
    bucket configured — the unit's environment, minus the unit."""
    bucket = FakeBucket()
    harvest(tmp_path / "raw", "usa_wa_operator", {"m:departed:2020-01-01": b"{}"})
    monkeypatch.setattr(backup_run, "make_client", lambda: FakeClient(bucket))
    monkeypatch.setattr(backup_run, "run_command", FakeRunner())
    monkeypatch.setenv("USA_WA_RAW_ROOT", str(tmp_path / "raw"))
    monkeypatch.setenv("USA_WA_BACKUP_BUCKET", BUCKET)
    monkeypatch.setenv("USA_WA_BACKUP_PREFIX", "usa-wa")
    monkeypatch.delenv("USA_WA_TEXT_BUCKET", raising=False)
    monkeypatch.delenv("USA_WA_DATASETS_ROOT", raising=False)
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.setattr(backup_run, "post_checkin", checkins)
    monkeypatch.setattr(backup_run.socket, "gethostname", lambda: "usa-wa")
    return bucket


class TestMain:
    def test_a_clean_run_exits_zero(self, wired) -> None:
        assert backup_run.main([]) == EXIT_OK
        assert any(name.startswith("db/usa-wa/") for name in wired.objects)

    def test_any_failure_exits_one(self, wired, monkeypatch) -> None:
        monkeypatch.setattr(backup_run, "run_command", FakeRunner(fail="pg_dump"))
        assert backup_run.main([]) == EXIT_FAILED

    def test_no_bucket_is_a_config_error_not_a_guess(self, wired, monkeypatch) -> None:
        monkeypatch.delenv("USA_WA_BACKUP_BUCKET")
        assert backup_run.main([]) == EXIT_CONFIG
        assert wired.objects == {}

    def test_a_misplaced_key_is_a_config_error(self, wired, monkeypatch) -> None:
        monkeypatch.setenv("CREDENTIALS_DIRECTORY", "/run/credentials/usa-wa-backup.service")
        monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/etc/usa-wa/co-usa-wa-backup.json")
        assert backup_run.main([]) == EXIT_CONFIG

    def test_a_client_that_cannot_be_built_is_a_failure(self, wired, monkeypatch) -> None:
        def broken():
            raise OSError("key unreadable")

        monkeypatch.setattr(backup_run, "make_client", broken)
        assert backup_run.main([]) == EXIT_FAILED

    def test_the_text_part_is_configured_by_the_environment(
        self, wired, checkins, tmp_path, monkeypatch
    ) -> None:
        harvest_text(tmp_path / "text", {"a": b"one"}, run_id=TEXT_RUN)
        (tmp_path / "receipts").mkdir()
        texts = FakeBucket(TEXT_BUCKET)
        monkeypatch.setattr(backup_run, "make_client", lambda: FakeClient(wired, texts))
        monkeypatch.setenv("USA_WA_TEXT_BUCKET", f" {TEXT_BUCKET} ")
        monkeypatch.setenv("USA_WA_TEXT_ROOT", str(tmp_path / "text"))
        monkeypatch.setenv("USA_WA_RECEIPTS_DIR", str(tmp_path / "receipts"))
        assert backup_run.main([]) == EXIT_OK
        assert len(texts.objects) == 2
        assert read_receipt(tmp_path / "receipts" / "text.json").objects == 1
        [(status, variables)] = checkins.calls
        assert status == "ok"
        assert (variables["text_uploaded"], variables["text_local"]) == (2, 2)
        assert variables["text_left"] == 0

    def test_the_datasets_part_is_configured_by_the_environment(
        self, wired, checkins, tmp_path, monkeypatch
    ) -> None:
        publish_version(tmp_path / "datasets", "persons", VERSION, {"data.csv": b"id\n"})
        (tmp_path / "receipts").mkdir()
        monkeypatch.setenv("USA_WA_DATASETS_ROOT", f" {tmp_path / 'datasets'} ")
        monkeypatch.setenv("USA_WA_RECEIPTS_DIR", str(tmp_path / "receipts"))
        assert backup_run.main([]) == EXIT_OK
        assert read_receipt(tmp_path / "receipts" / "datasets.json").objects == 1
        [(status, variables)] = checkins.calls
        assert status == "ok"
        assert {k: v for k, v in variables.items() if k.startswith("datasets_")} == {
            "datasets_uploaded": 2,
            "datasets_versions": 1,
            "datasets_confirmed_versions": 1,
            "datasets_left": 0,
        }

    def test_dry_run_ships_nothing(self, wired) -> None:
        assert backup_run.main(["--dry-run"]) == EXIT_OK
        assert wired.objects == {}


class TestCheckIn:
    """Every run reports to the dead-man monitor, success or not (#455): the monitor
    alarms on silence, so a run that ends without a check-in reads as a dead job."""

    def test_a_clean_run_checks_in_ok_with_its_summary(self, wired, checkins) -> None:
        assert backup_run.main([]) == EXIT_OK
        [(status, variables)] = checkins.calls
        assert status == "ok"
        assert variables["source_host"] == "usa-wa"
        assert variables["outcome"] == "ok"
        assert variables["object"].startswith(f"gs://{BUCKET}/db/usa-wa/")
        assert variables["alembic_head"] == "abc123"
        assert variables["raw_uploaded"] == 2
        assert not any(
            name.startswith(("text_", "datasets_")) for name in variables
        )  # neither is on

    def test_a_failed_half_checks_in_alert_naming_it(self, wired, checkins, monkeypatch) -> None:
        monkeypatch.setattr(backup_run, "run_command", FakeRunner(fail="pg_dump"))
        assert backup_run.main([]) == EXIT_FAILED
        assert checkins.calls == [
            (
                "alert",
                {
                    "source_host": "usa-wa",
                    "outcome": "failed",
                    "error": "db: pg_dump exited 1: pg_dump: boom",
                },
            )
        ]

    def test_two_failed_halves_are_one_alert(self, wired, checkins, monkeypatch, tmp_path) -> None:
        monkeypatch.setattr(backup_run, "run_command", FakeRunner(fail="pg_dump"))
        monkeypatch.setenv("USA_WA_RAW_ROOT", str(tmp_path / "nowhere"))
        assert backup_run.main([]) == EXIT_FAILED
        [(status, variables)] = checkins.calls
        assert status == "alert"
        assert variables["error"] == (
            f"db: pg_dump exited 1: pg_dump: boom; raw: no raw store at {tmp_path / 'nowhere'}"
        )

    def test_a_config_error_checks_in_alert(self, wired, checkins, monkeypatch) -> None:
        monkeypatch.delenv("USA_WA_BACKUP_BUCKET")
        assert backup_run.main([]) == EXIT_CONFIG
        assert checkins.calls == [
            (
                "alert",
                {
                    "source_host": "usa-wa",
                    "outcome": "failed",
                    "error": "USA_WA_BACKUP_BUCKET not set",
                },
            )
        ]

    def test_a_failed_preflight_checks_in_alert(self, wired, checkins, monkeypatch) -> None:
        monkeypatch.setattr(backup_run, "make_client", lambda: FakeClient(missing=True))
        assert backup_run.main([]) == EXIT_FAILED
        [(status, variables)] = checkins.calls
        assert status == "alert"
        assert "not found" in variables["error"]

    def test_a_client_that_cannot_be_built_checks_in_alert(
        self, wired, checkins, monkeypatch
    ) -> None:
        def broken():
            raise OSError("key unreadable")

        monkeypatch.setattr(backup_run, "make_client", broken)
        assert backup_run.main([]) == EXIT_FAILED
        assert checkins.calls[0][1]["error"] == "OSError: key unreadable"

    def test_an_error_that_escapes_still_checks_in(self, wired, checkins, monkeypatch) -> None:
        """A programming error the handler did not anticipate still fails the run —
        and still reports, or the monitor hears silence and calls it a dead job."""

        def broken(environ):
            raise TypeError("unexpected")

        monkeypatch.setattr(backup_run, "misplaced_key", broken)
        assert backup_run.main([]) == EXIT_FAILED
        assert checkins.calls == [
            (
                "alert",
                {"source_host": "usa-wa", "outcome": "failed", "error": "TypeError: unexpected"},
            )
        ]

    def test_a_dry_run_never_checks_in(self, wired, checkins) -> None:
        """A rehearsal ships nothing; an ``ok`` from it would tell the monitor the
        night's backup is in the bucket."""
        assert backup_run.main(["--dry-run"]) == EXIT_OK
        assert checkins.calls == []

    def test_a_check_in_that_does_not_land_leaves_the_exit_alone(self, wired, monkeypatch) -> None:
        monkeypatch.setattr(backup_run, "post_checkin", lambda *a, **k: False)
        assert backup_run.main([]) == EXIT_OK
