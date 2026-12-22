"""The OCR Phase A harvest (#761, spec § Harvest and refresh): the paced backfill and the
nightly refresh, one planner over the raw store, replayed against a fake file server."""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest
import respx
from ocrfiles_fakes import HOST, NEW, FakeOcrServer, small_rcw, small_wac

from clearinghouse_core.job import EXIT_DEGRADED, EXIT_FAILED, EXIT_OK
from clearinghouse_core.rawstore import PROVENANCE_FETCHED, PROVENANCE_KEY, RawStore
from clearinghouse_core.testing import patch_job_runtime
from usa_wa_adapter_legislature.committee_actions.raw_backfill import exclusive_lock
from usa_wa_adapter_legislature.ocrfiles import raw_harvest as raw_harvest_module
from usa_wa_adapter_legislature.ocrfiles.coverage import CODE, STATUTE
from usa_wa_adapter_legislature.ocrfiles.raw_harvest import (
    LOCK_NAME,
    MODE_BACKFILL,
    MODE_REFRESH,
    harvest_ocrfiles_raw,
    lock_path,
)


@pytest.fixture
def server() -> Iterator[FakeOcrServer]:
    fake = FakeOcrServer()
    with respx.mock(assert_all_called=False) as router:
        router.route(host=HOST).mock(side_effect=fake.handler)
        yield fake


@pytest.fixture
def published(server) -> FakeOcrServer:
    small_rcw().publish(server)
    small_wac().publish(server)
    return server


def _entries(root, code) -> list[dict]:
    store = RawStore(root, code.slug)
    return [
        entry
        for path in store.manifest_paths()
        for entry in json.loads(path.read_text())["entries"]
    ]


async def _backfill(root, cap: int = 1000, **kwargs):
    return await harvest_ocrfiles_raw(root, mode=MODE_BACKFILL, max_requests=cap, **kwargs)


async def _refresh(root, cap: int = 1000, **kwargs):
    return await harvest_ocrfiles_raw(root, mode=MODE_REFRESH, max_requests=cap, **kwargs)


RCW_ORDER = [
    "/Law/LawPublishInfo/RcwPublishInfo.xml",
    "/Law/RCW/",
    "/Law/RCW/RCW  15  TITLE/",
    "/Law/RCW/RCW  9A  TITLE/",
    "/Law/RCW/RCW  15  TITLE/RCW  15   TITLE/RCW  15   TITLE.htm",
    "/Law/RCW/RCW  9A  TITLE/RCW  9A   TITLE/RCW  9A   TITLE.htm",
    "/Law/RCW/RCW  15  TITLE/RCW  15 . 14  CHAPTER/RCW  15 . 14  CHAPTER.htm",
    "/Law/RCW/RCW  15  TITLE/RCW  15 . 140  CHAPTER/RCW  15 . 140  CHAPTER.htm",
    "/Law/RCW/RCW  9A  TITLE/RCW  9A . 04  CHAPTER/RCW  9A . 04  CHAPTER.htm",
]


class TestBackfill:
    async def test_lands_every_wire_in_the_spec_order(self, tmp_path, published) -> None:
        """Publish-info first (both codes), then root, title listings, title digests, then
        chapter digests."""
        summary = await _backfill(tmp_path)
        paths = published.paths()
        assert paths[:2] == [RCW_ORDER[0], "/Law/LawPublishInfo/WacPublishInfo.xml"]
        assert [p for p in paths[2:] if "/RCW/" in p] == RCW_ORDER[1:]
        assert len(paths) == 9 + 6
        assert summary.requests == 15
        assert summary.paused is None
        rcw = summary.codes["rcw"]
        assert rcw["complete"] is True
        assert rcw["outstanding"] == 0
        assert rcw["currency_date"] == "2026-12-09"
        assert summary.codes["wac"]["wsr_issue"] == "26-24"
        assert summary.codes["wac"]["complete"] is True
        assert not summary.degraded

    async def test_ids_validators_and_listing_dates_are_recorded(self, tmp_path, published):
        await _backfill(tmp_path)
        entries = {e["resource_id"]: e for e in _entries(tmp_path, STATUTE)}
        assert set(entries) == {
            "rcw-publish",
            "rcw-root",
            "rcw-title:15",
            "rcw-title:9A",
            "rcw-title-digest:15",
            "rcw-title-digest:9A",
            "rcw-digest:15.14",
            "rcw-digest:15.140",
            "rcw-digest:9A.04",
        }
        digest = entries["rcw-digest:15.140"]
        assert digest["status"] == "ok"
        assert digest[PROVENANCE_KEY] == PROVENANCE_FETCHED
        assert digest["etag"].startswith('"')
        assert digest["last_modified"] == "Wed, 09 Dec 2026 16:18:08 GMT"
        assert digest["listed_modified"] == "2024-07-12T08:13"
        assert digest["url"].startswith("https://lawfilesext.leg.wa.gov/Law/RCW/")
        listing = entries["rcw-title:15"]
        assert "etag" not in listing  # listings send no validators
        assert listing["listed_modified"] == "2024-07-12T08:13"
        assert "listed_modified" not in entries["rcw-root"]
        wac = {e["resource_id"] for e in _entries(tmp_path, CODE)}
        assert "wac-digest:314-55" in wac

    async def test_resumes_where_the_cap_stopped_it(self, tmp_path, published) -> None:
        first = await _backfill(tmp_path, cap=6)
        assert first.requests == 6
        assert first.paused is not None
        assert not first.degraded  # a pause is a plan, not a failure
        assert first.codes["rcw"]["complete"] is False
        published.requests.clear()
        second = await _backfill(tmp_path)
        assert second.paused is None
        # Two 304 probes, then only what the first run didn't land.
        assert published.conditional() == 2
        fetched = second.requests - 2
        assert fetched == 15 - 6
        assert second.codes["rcw"]["complete"] and second.codes["wac"]["complete"]
        landed = [e["resource_id"] for e in _entries(tmp_path, STATUTE) if e["status"] == "ok"]
        assert len(landed) == len(set(landed))  # nothing fetched twice

    async def test_the_cap_holds_both_probes_first(self, tmp_path, published) -> None:
        """Both codes are probed before any other request, so a cap never starves the WAC's
        daily probe."""
        await _backfill(tmp_path, cap=3)
        assert published.paths()[:2] == [
            "/Law/LawPublishInfo/RcwPublishInfo.xml",
            "/Law/LawPublishInfo/WacPublishInfo.xml",
        ]

    async def test_a_spent_budget_pauses_it_like_the_cap(self, tmp_path, published) -> None:
        """The nightly's TimeoutStartSec bounds the refresh in time, not only in requests: a
        slow or retrying host must not cost the chain its publish."""
        ticks = iter(range(0, 10_000, 60))  # a minute per look at the clock
        summary = await _backfill(tmp_path, budget_minutes=3.5, clock=lambda: next(ticks))
        assert summary.paused == "the 3.5-minute budget is spent"
        assert 0 < summary.requests < 15
        assert not summary.degraded

    async def test_one_code_alone(self, tmp_path, published) -> None:
        summary = await _backfill(tmp_path, codes=(CODE,))
        assert set(summary.codes) == {"wac"}
        assert all("/WAC/" in p or "Wac" in p for p in published.paths())


class TestRefresh:
    async def test_a_quiet_night_is_two_304s(self, tmp_path, published) -> None:
        await _backfill(tmp_path)
        published.requests.clear()
        summary = await _refresh(tmp_path)
        assert summary.requests == 2
        assert published.conditional() == 2
        assert summary.codes["rcw"]["probe"] == "not-modified"
        assert summary.codes["rcw"]["complete"] is True
        assert not summary.degraded  # a 304 is landed (spec § Validators and 304s)
        [probe] = [
            e
            for e in _entries(tmp_path, STATUTE)
            if e["resource_id"] == "rcw-publish" and e["status"] == "skipped"
        ]
        assert probe["not_modified"] is True
        assert probe["sha256"] is None

    async def test_while_the_backfill_is_outstanding_it_only_probes(self, tmp_path, published):
        summary = await _refresh(tmp_path)
        assert summary.requests == 2
        assert summary.codes["rcw"]["deferred"] == "the backfill is outstanding"
        assert not summary.degraded

    async def test_a_few_new_resources_are_its_own_to_fetch(self, tmp_path, published) -> None:
        """A handful never fetched (new chapters after the backfill) is the refresh's; a
        backfill's worth is left to the backfill unit."""
        await _backfill(tmp_path, cap=6, codes=(STATUTE,))  # every RCW chapter outstanding
        summary = await _refresh(tmp_path, codes=(STATUTE,), backfill_limit=3)
        assert summary.codes["rcw"]["deferred"] is None
        assert summary.codes["rcw"]["complete"]

    async def test_a_root_never_fetched_is_the_backfills(self, tmp_path, published) -> None:
        summary = await _refresh(tmp_path, codes=(CODE,), backfill_limit=1000)
        assert summary.codes["wac"]["deferred"] == "the backfill is outstanding"

    async def test_a_currency_move_relists_and_sweeps_every_digest(self, tmp_path, server):
        rcw, wac = small_rcw(), small_wac()
        rcw.publish(server)
        wac.publish(server)
        await _backfill(tmp_path)
        rcw.currency = "December 20, 2026"
        rcw.titles["15"]["15.140"].append(("15.140.030", "Hemp plan."))  # dir date unmoved
        rcw.titles["15"]["15.150"] = [("15.150.010", "New.")]  # a new chapter
        rcw.modified["15"] = NEW  # title 15's directory moved; its digest changed
        rcw.publish(server)
        server.requests.clear()
        summary = await _refresh(tmp_path)
        out = summary.codes["rcw"]
        assert out["probe"] == "ok"
        assert out["currency_date"] == "2026-12-20"
        paths = server.paths()
        assert paths.count("/Law/RCW/") == 1
        assert sum(p.endswith("TITLE/") for p in paths) == 2  # both title listings
        assert out["new"] == 1  # 15.150
        assert out["sweep"] == {
            "changed_listed": 1,  # the title 15 digest
            "changed_unlisted": 1,  # 15.140: changed, its directory date didn't move
            "unchanged_moved": 0,
            "unchanged": 3,  # the 9A digest, 15.14, 9A.04
        }
        assert out["complete"] is True
        assert summary.codes["wac"]["probe"] == "not-modified"
        # RCW: probe, root, 2 listings, 2 title digests, 3 old chapters, 1 new; WAC: probe.
        assert summary.requests == 11

    async def test_the_snapshot_is_incomplete_until_the_sweep_finishes(self, tmp_path, server):
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        rcw.currency = "December 20, 2026"
        rcw.publish(server)
        summary = await _refresh(tmp_path, cap=5)  # 2 probes, root, 2 listings
        assert summary.codes["rcw"]["complete"] is False
        assert summary.codes["rcw"]["outstanding"] == 5
        summary = await _refresh(tmp_path)
        assert summary.codes["rcw"]["complete"] is True

    async def test_proven_directory_dates_end_the_sweep(self, tmp_path, server, monkeypatch):
        monkeypatch.setattr(raw_harvest_module, "PROVEN_DIRECTORY_DATES", frozenset({"rcw"}))
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        rcw.currency = "December 20, 2026"
        rcw.modified["9A.04"] = NEW
        rcw.titles["9A"]["9A.04"].append(("9A.04.020", "Purposes."))
        rcw.publish(server)
        server.requests.clear()
        summary = await _refresh(tmp_path)
        digests = [p for p in server.paths() if p.endswith(".htm")]
        assert digests == [
            "/Law/RCW/RCW  9A  TITLE/RCW  9A . 04  CHAPTER/RCW  9A . 04  CHAPTER.htm"
        ]
        assert summary.codes["rcw"]["sweep"]["changed_listed"] == 1
        assert summary.codes["rcw"]["complete"] is True


class TestFailures:
    async def test_a_failed_digest_is_recorded_counted_and_retried(self, tmp_path, published):
        url = next(u for u in published.files if "15%20.%20140" in u and u.endswith(".htm"))
        held = published.files.pop(url)
        summary = await _backfill(tmp_path)
        out = summary.codes["rcw"]
        assert out["errors"] == 1
        assert out["error_ids"] == ["rcw-digest:15.140"]
        assert out["complete"] is False
        assert summary.degraded
        [err] = [e for e in _entries(tmp_path, STATUTE) if e["status"] == "err"]
        assert err["resource_id"] == "rcw-digest:15.140"
        assert "404" in err["error"]
        published.files[url] = held
        published.requests.clear()
        again = await _backfill(tmp_path)
        assert again.codes["rcw"]["complete"] is True
        assert [p for p in published.paths() if p.endswith(".htm")] == [
            "/Law/RCW/RCW  15  TITLE/RCW  15 . 140  CHAPTER/RCW  15 . 140  CHAPTER.htm"
        ]

    async def test_a_failed_probe_stops_that_code_and_no_other(self, tmp_path, published) -> None:
        published.files[
            "https://lawfilesext.leg.wa.gov/Law/LawPublishInfo/RcwPublishInfo.xml"
        ].status = 500
        summary = await _backfill(tmp_path)
        assert summary.codes["rcw"]["probe"] == "failed"
        assert summary.codes["wac"]["complete"] is True
        assert not any("/RCW/" in p for p in published.paths())
        assert summary.degraded

    async def test_an_unreadable_probe_is_degraded(self, tmp_path, published) -> None:
        url = "https://lawfilesext.leg.wa.gov/Law/LawPublishInfo/RcwPublishInfo.xml"
        published.files[url].body = b"<html>maintenance</html>"
        summary = await _backfill(tmp_path)
        assert summary.codes["rcw"]["probe"] == "unreadable"
        assert summary.degraded

    async def test_an_unreadable_listing_is_degraded_and_asked_again(self, tmp_path, published):
        url = next(u for u in published.files if u.endswith("9A%20%20TITLE/"))
        good = published.files[url].body
        published.files[url].body = b"<html>Server Error</html>"
        summary = await _backfill(tmp_path)
        assert summary.codes["rcw"]["unreadable"]
        assert summary.degraded
        assert summary.codes["rcw"]["complete"] is False
        published.files[url].body = good
        published.requests.clear()
        again = await _backfill(tmp_path)
        assert "/Law/RCW/RCW  9A  TITLE/" in published.paths()
        assert again.codes["rcw"]["complete"] is True


class TestCli:
    def test_backfill_exits_ok(self, tmp_path, published, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        argv = ["--root", str(tmp_path), "--mode", "backfill", "--max-requests", "100"]
        assert raw_harvest_module.main(argv) == EXIT_OK
        assert len(published.requests) == 15

    def test_the_nightly_default_is_a_capped_refresh(self, tmp_path, published, monkeypatch):
        patch_job_runtime(monkeypatch)
        assert raw_harvest_module.main(["--root", str(tmp_path)]) == EXIT_OK
        assert len(published.requests) == 2  # the backfill is outstanding: probes only

    def test_a_failed_probe_exits_degraded(self, tmp_path, published, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        published.files[
            "https://lawfilesext.leg.wa.gov/Law/LawPublishInfo/WacPublishInfo.xml"
        ].status = 404
        assert raw_harvest_module.main(["--root", str(tmp_path)]) == EXIT_DEGRADED

    def test_a_held_lock_skips_the_refresh(self, tmp_path, server, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        path = lock_path(tmp_path)
        path.parent.mkdir(parents=True)
        with exclusive_lock(path) as free:
            assert free
            assert raw_harvest_module.main(["--root", str(tmp_path)]) == EXIT_OK
        assert server.requests == []
        assert path.name == LOCK_NAME

    def test_a_held_lock_fails_the_backfill(self, tmp_path, server, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        path = lock_path(tmp_path)
        path.parent.mkdir(parents=True)
        with exclusive_lock(path):
            argv = ["--root", str(tmp_path), "--mode", "backfill"]
            assert raw_harvest_module.main(argv) == EXIT_FAILED
        assert server.requests == []

    def test_pause_seconds_is_clamped_to_the_floor(self, tmp_path, server, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        seen: list[float] = []
        monkeypatch.setattr(raw_harvest_module, "configure_ocrfiles_rate_limit", seen.append)
        small_rcw().publish(server)
        small_wac().publish(server)
        raw_harvest_module.main(["--root", str(tmp_path), "--pause-seconds", "0.2"])
        assert seen == [0.2]  # the transport clamps it (test_ocrfiles_transport)


@pytest.mark.parametrize(
    ("argv", "slug"),
    [
        ([], "ocrfiles-refresh"),
        (["--mode", "backfill"], "ocrfiles-backfill"),
        (["--mode=backfill", "--root", "x"], "ocrfiles-backfill"),
        (["--root", "backfill"], "ocrfiles-refresh"),
    ],
)
def test_each_mode_has_its_own_ledger_slug(argv, slug) -> None:
    assert raw_harvest_module._job_slug(argv) == slug
