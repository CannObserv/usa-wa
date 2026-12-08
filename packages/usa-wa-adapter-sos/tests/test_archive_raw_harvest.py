"""Results-archive raw harvest (#638): one workbook into the raw store, and the monthly
conditional re-check as a dry run of the same code.

A scripted fake client stands in for the transport (whose own tests replay cassettes), so
every case also counts the requests a run makes: a quiet month is exactly two, and a 304.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
from archive_fakes import archive_workbook

from clearinghouse_core.job import EXIT_DEGRADED
from clearinghouse_core.rawstore import RawStore, verify_store
from clearinghouse_core.testing import patch_job_runtime
from usa_wa_adapter_sos.archive import raw_harvest
from usa_wa_adapter_sos.archive.raw_harvest import JOB_SLUG, harvest_archive
from usa_wa_adapter_sos.archive.resources import ARCHIVE_RESOURCE_ID
from usa_wa_adapter_sos.archive.transport import WorkbookFetch, WorkbookUnlocatable
from usa_wa_adapter_sos.coverage import SOS_RESULTS_ARCHIVE_SOURCE_SLUG

URL = "https://www.sos.wa.gov/sites/default/files/2026-04/Archive.xlsx"
MOVED = "https://www.sos.wa.gov/sites/default/files/2027-02/Archive.xlsx"
ETAG = '"69ded51b-263345"'
LAST_MODIFIED = "Wed, 15 Apr 2026 00:00:27 GMT"
WIRE = archive_workbook()


@dataclass
class FakeClient:
    """The transport's two calls, scripted. ``etag``/``last_modified`` are what the server
    currently sends; it answers 304 when a request carries the matching ones."""

    url: str = URL
    wire: bytes = WIRE
    etag: str | None = ETAG
    last_modified: str | None = LAST_MODIFIED
    unlocatable: tuple[str, ...] | None = None
    outage: bool = False
    calls: list[tuple] = field(default_factory=list)

    async def __aenter__(self) -> FakeClient:
        return self

    async def __aexit__(self, *exc) -> None:
        return None

    async def resolve_workbook_url(self) -> str:
        self.calls.append(("landing",))
        if self.outage:
            raise httpx.ConnectError("sos.wa.gov down")
        if self.unlocatable is not None:
            raise WorkbookUnlocatable(self.unlocatable)
        return self.url

    async def fetch_workbook(self, url, *, etag=None, last_modified=None) -> WorkbookFetch:
        self.calls.append(("workbook", url, etag, last_modified))
        matches = (etag is not None and etag == self.etag) or (
            etag is None and last_modified is not None and last_modified == self.last_modified
        )
        return WorkbookFetch(
            url=url,
            status=304 if matches else 200,
            wire=None if matches else self.wire,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            etag=self.etag,
            last_modified=self.last_modified,
        )


def _store(root: Path) -> RawStore:
    return RawStore(root, SOS_RESULTS_ARCHIVE_SOURCE_SLUG)


def _entries(root: Path) -> list[dict]:
    return [
        entry
        for path in _store(root).manifest_paths()
        for entry in json.loads(path.read_text())["entries"]
    ]


async def _archived(root: Path, **client) -> FakeClient:
    fake = FakeClient(**client)
    summary = await harvest_archive(root, client=fake)
    assert summary.recorded and not summary.degraded
    return fake


def test_the_job_has_its_own_ledger_slug() -> None:
    """Separate from ``sos-raw-harvest``, whose nightly 404 counters it must not share."""
    assert JOB_SLUG == "sos-results-archive-harvest"
    assert ARCHIVE_RESOURCE_ID == "sos-results-archive:workbook"


class TestFirstArchive:
    async def test_records_the_workbook_with_its_validators(self, tmp_path) -> None:
        fake = await _archived(tmp_path)
        [entry] = _entries(tmp_path)
        assert entry["resource_id"] == ARCHIVE_RESOURCE_ID
        assert entry["url"] == URL
        assert (entry["etag"], entry["last_modified"]) == (ETAG, LAST_MODIFIED)
        assert entry["sheets"] == ["Elections Database"]
        assert _store(tmp_path).object_path(entry["sha256"]).read_bytes() == WIRE
        # One landing GET, one unconditional workbook GET.
        assert fake.calls == [("landing",), ("workbook", URL, None, None)]

    async def test_the_integrity_sweep_covers_the_new_slug(self, tmp_path) -> None:
        """No registration step: ``verify_store`` walks every slug under the root."""
        await _archived(tmp_path)
        result = verify_store(tmp_path)
        assert result.clean and result.objects_verified == 1

    async def test_a_dry_run_before_any_archive_fetches_no_workbook(self, tmp_path) -> None:
        fake = FakeClient()
        summary = await harvest_archive(tmp_path, dry_run=True, client=fake)
        assert summary.degraded and summary.changes == ("never_archived",)
        assert fake.calls == [("landing",)]
        assert not _store(tmp_path).manifest_paths()


class TestMonthlyRecheck:
    async def test_a_quiet_month_is_two_requests_and_a_304(self, tmp_path) -> None:
        await _archived(tmp_path)
        fake = FakeClient()
        summary = await harvest_archive(tmp_path, dry_run=True, client=fake)
        assert summary.not_modified and not summary.degraded
        assert fake.calls == [("landing",), ("workbook", URL, ETAG, LAST_MODIFIED)]
        assert len(_store(tmp_path).manifest_paths()) == 1

    async def test_a_new_edition_under_the_same_href_is_news(self, tmp_path) -> None:
        await _archived(tmp_path)
        fake = FakeClient(wire=archive_workbook(edition="2027"), etag='"new"')
        summary = await harvest_archive(tmp_path, dry_run=True, client=fake)
        assert summary.degraded and summary.changes == ("new_edition",)
        assert len(_store(tmp_path).manifest_paths()) == 1  # a dry run writes nothing

    async def test_a_moved_href_is_fetched_whole_and_is_news(self, tmp_path) -> None:
        """A re-upload moves the link: the stored validators belong to the old URL, so the
        new one is fetched unconditionally, and the change is reported even when the bytes
        are the same, because the citation URL must be re-recorded."""
        await _archived(tmp_path)
        fake = FakeClient(url=MOVED)
        summary = await harvest_archive(tmp_path, dry_run=True, client=fake)
        assert summary.degraded and summary.changes == ("moved",)
        assert fake.calls == [("landing",), ("workbook", MOVED, None, None)]

    async def test_a_moved_href_with_new_bytes_names_both(self, tmp_path) -> None:
        await _archived(tmp_path)
        fake = FakeClient(url=MOVED, wire=archive_workbook(edition="2027"))
        summary = await harvest_archive(tmp_path, dry_run=True, client=fake)
        assert summary.changes == ("moved", "new_edition")

    async def test_the_real_run_after_a_move_quiets_the_next_month(self, tmp_path) -> None:
        await _archived(tmp_path)
        await _archived(tmp_path, url=MOVED)
        fake = FakeClient(url=MOVED)
        summary = await harvest_archive(tmp_path, dry_run=True, client=fake)
        assert summary.not_modified and not summary.degraded
        assert _store(tmp_path).latest()[ARCHIVE_RESOURCE_ID]["sha256"] == summary.sha256

    async def test_new_validators_on_the_same_bytes_are_news(self, tmp_path) -> None:
        """Else every month re-downloads 2.5 MB on stale validators, never a 304."""
        await _archived(tmp_path)
        fake = FakeClient(etag='"rotated"', last_modified="Thu, 01 Jan 2027 00:00:00 GMT")
        summary = await harvest_archive(tmp_path, dry_run=True, client=fake)
        assert summary.degraded and summary.changes == ("validators_changed",)

    async def test_a_200_on_the_same_bytes_and_validators_stays_quiet(self, tmp_path) -> None:
        """A server that ignores the condition costs a download, not an alert."""
        await _archived(tmp_path)

        class Unconditional(FakeClient):
            async def fetch_workbook(self, url, *, etag=None, last_modified=None):
                return await super().fetch_workbook(url)

        summary = await harvest_archive(tmp_path, dry_run=True, client=Unconditional())
        assert not summary.degraded and not summary.not_modified and summary.changes == ()

    async def test_no_stored_validator_means_a_full_download_never_an_error(self, tmp_path) -> None:
        await _archived(tmp_path, etag=None, last_modified=None)
        fake = FakeClient(etag=None, last_modified=None)
        summary = await harvest_archive(tmp_path, dry_run=True, client=fake)
        assert not summary.degraded and summary.changes == ()
        assert fake.calls == [("landing",), ("workbook", URL, None, None)]


class TestOperatorConditions:
    @pytest.mark.parametrize("dry_run", [False, True])
    async def test_an_unlocatable_workbook_is_degraded(self, tmp_path, dry_run) -> None:
        fake = FakeClient(unlocatable=("/a.xlsx", "/b.xlsx"))
        summary = await harvest_archive(tmp_path, dry_run=dry_run, client=fake)
        assert summary.degraded and summary.error == "unlocatable"
        assert fake.calls == [("landing",)]

    async def test_bytes_that_are_no_workbook_are_never_archived(self, tmp_path) -> None:
        fake = FakeClient(wire=b"<html>maintenance</html>")
        summary = await harvest_archive(tmp_path, client=fake)
        assert summary.degraded and summary.error == "unreadable"
        assert not _store(tmp_path).manifest_paths()

    async def test_an_outage_raises_and_writes_nothing(self, tmp_path) -> None:
        with pytest.raises(httpx.ConnectError):
            await harvest_archive(tmp_path, client=FakeClient(outage=True))
        assert not _store(tmp_path).manifest_paths()


class TestJob:
    def _main(self, monkeypatch, tmp_path, fake, *argv) -> int:
        patch_job_runtime(monkeypatch)
        monkeypatch.setattr(raw_harvest, "ArchiveClient", lambda: fake)
        return raw_harvest.main(["--root", str(tmp_path), *argv])

    def test_a_first_archive_exits_0(self, monkeypatch, tmp_path) -> None:
        assert self._main(monkeypatch, tmp_path, FakeClient()) == 0

    def test_news_on_the_dry_run_exits_4(self, monkeypatch, tmp_path) -> None:
        assert self._main(monkeypatch, tmp_path, FakeClient(), "--dry-run") == EXIT_DEGRADED

    def test_a_quiet_dry_run_exits_0(self, monkeypatch, tmp_path) -> None:
        assert self._main(monkeypatch, tmp_path, FakeClient()) == 0
        assert self._main(monkeypatch, tmp_path, FakeClient(), "--dry-run") == 0

    def test_an_outage_exits_1(self, monkeypatch, tmp_path) -> None:
        assert self._main(monkeypatch, tmp_path, FakeClient(outage=True)) == 1
