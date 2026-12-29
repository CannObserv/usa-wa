"""The OCR Phase A harvest (#761, spec § Harvest and refresh): the paced backfill and the
nightly refresh, one planner over the raw store, replayed against a fake file server."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
import respx
from ocrfiles_fakes import HOST, NEW, FakeCode, FakeOcrServer, empty_listing, small_rcw, small_wac

from clearinghouse_core.job import EXIT_DEGRADED, EXIT_FAILED, EXIT_OK
from clearinghouse_core.rawstore import PROVENANCE_FETCHED, PROVENANCE_KEY, RawStore
from clearinghouse_core.testing import patch_job_runtime
from usa_wa_adapter_legislature.committee_actions.raw_backfill import exclusive_lock
from usa_wa_adapter_legislature.ocrfiles import raw_harvest as raw_harvest_module
from usa_wa_adapter_legislature.ocrfiles import snapshot as snapshot_module
from usa_wa_adapter_legislature.ocrfiles.coverage import CODE, STATUTE
from usa_wa_adapter_legislature.ocrfiles.raw_harvest import (
    DEFERRED_BACKFILL_RUNNING,
    DEFERRED_TO_BACKFILL,
    HOLDS,
    LOCK_NAME,
    MODE_BACKFILL,
    MODE_REFRESH,
    harvest_ocrfiles_raw,
    lock_path,
)
from usa_wa_adapter_legislature.ocrfiles.transport import configure_ocrfiles_backoff
from usa_wa_common.register_calendar import overdue_wac_update

PUBLISH_RCW = "https://lawfilesext.leg.wa.gov/Law/LawPublishInfo/RcwPublishInfo.xml"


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


def _day(days: int) -> datetime:
    """A recording time ``days`` on from now."""
    return datetime.now(UTC) + timedelta(days=days)


def _later() -> datetime:
    """Twelve days on: the backfill unit has been idle long enough to be retired."""
    return datetime.now(UTC) + timedelta(days=12)


async def _refresh(root, cap: int = 1000, now=_later, **kwargs):
    return await harvest_ocrfiles_raw(root, mode=MODE_REFRESH, max_requests=cap, now=now, **kwargs)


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
        assert {e["mode"] for e in entries.values()} == {"backfill"}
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


class TestLeftovers:
    async def test_a_chapter_its_title_digest_does_not_name_is_never_asked(
        self, tmp_path, server
    ) -> None:
        """35.66 and six more (2026-12-22): a 404 apiece, or an old page to publish."""
        rcw = small_rcw()
        rcw.unnamed = {"15.140"}
        rcw.publish(server)
        small_wac().publish(server)
        summary = await _backfill(tmp_path)
        assert not [p for p in server.paths() if "15 . 140" in p]
        out = summary.codes["rcw"]
        assert out["leftover"] == ["rcw-digest:15.140"]
        assert out["chapters"] == 2
        assert out["outstanding"] == 0
        assert out["complete"] is True
        assert not summary.degraded

    async def test_a_chapter_formerly_codified_is_never_asked(self, tmp_path, server) -> None:
        """The WAC's 133 (2026-12-24): a 404 apiece, and an alert for each."""
        small_rcw().publish(server)
        wac = small_wac()
        wac.titles["98"] = {"98-08": [("98-08-010", "Old.")]}
        wac.unnamed, wac.formerly = {"98-08"}, {"98": ["Chapter 98-08"]}
        wac.publish(server)
        summary = await _backfill(tmp_path)
        assert not [p for p in server.paths() if "98 - 08" in p]
        out = summary.codes["wac"]
        assert out["leftover"] == ["wac-digest:98-08"]
        assert out["complete"] is True
        assert not summary.degraded

    async def test_leftovers_are_not_never_fetched(self, tmp_path, server) -> None:
        """Else a code with more of them than the refresh takes is stranded for good."""
        rcw = small_rcw()
        rcw.unnamed = {"15.140"}
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        summary = await _refresh(tmp_path, backfill_limit=0)
        assert summary.codes["rcw"]["deferred"] is None
        assert not summary.degraded

    async def test_a_run_stopped_after_relisting_strands_no_leftovers(
        self, tmp_path, server
    ) -> None:
        """The new listing is newer than the title digest held: what that digest left unnamed
        stays out of the backlog, and only a chapter it never saw listed is new."""
        rcw = small_rcw()
        rcw.unnamed = {"15.140"}
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        rcw.currency = "December 20, 2026"
        rcw.publish(server)
        await _refresh(tmp_path, cap=5)  # probes, root, both title listings
        summary = await _refresh(tmp_path, backfill_limit=0)
        assert summary.codes["rcw"]["stranded"] is False
        assert summary.codes["rcw"]["complete"] is True

    async def test_an_error_page_for_a_listing_strands_no_leftovers(self, tmp_path, server):
        rcw = small_rcw()
        rcw.unnamed = {"15.140"}
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        rcw.currency = "December 20, 2026"
        rcw.publish(server)
        url = "https://lawfilesext.leg.wa.gov/Law/RCW/RCW%20%2015%20%20TITLE/"
        server.files[url].body = b"<html>Down for maintenance</html>"
        await _refresh(tmp_path, cap=5)
        summary = await _refresh(tmp_path, backfill_limit=0)
        assert summary.codes["rcw"]["deferred"] is None
        assert summary.codes["rcw"]["stranded"] is False

    async def test_one_whose_title_digest_failed_is_asked(self, tmp_path, server) -> None:
        rcw = small_rcw()
        rcw.unnamed = {"15.140"}
        rcw.publish(server)
        small_wac().publish(server)
        url = next(u for u in server.files if u.endswith("15%20%20%20TITLE.htm"))
        server.files[url].status = 404
        await _backfill(tmp_path)
        assert [p for p in server.paths() if "15 . 140" in p]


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
        assert summary.codes["rcw"]["deferred"] == DEFERRED_TO_BACKFILL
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
        assert summary.codes["wac"]["deferred"] == DEFERRED_TO_BACKFILL
        assert not summary.degraded  # before the window: the backfill never ran

    @pytest.mark.parametrize("days", [0, 3, 9])
    async def test_while_the_backfill_runs_or_pauses_the_refresh_only_probes(
        self, tmp_path, server, days
    ) -> None:
        """Review rounds 3 and 4: a backfill that asked anything in the last ten days owns the
        work, even a nearly-done one at a late currency move: the two modes never share a day,
        and a skipped run or a pause (the 01-08 to 01-14 freeze) is neither a hand-over nor a
        stranded code."""
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path, cap=8, codes=(STATUTE,))  # all but one RCW digest
        rcw.currency = "December 20, 2026"
        rcw.publish(server)
        server.requests.clear()
        summary = await _refresh(
            tmp_path, codes=(STATUTE,), now=lambda: datetime.now(UTC) + timedelta(days=days)
        )
        assert summary.codes["rcw"]["deferred"] == DEFERRED_BACKFILL_RUNNING
        assert summary.codes["rcw"]["stranded"] is False
        assert summary.requests == 1  # the probe
        assert not summary.degraded

    async def test_a_code_stranded_after_the_backfill_retired_is_loud(self, tmp_path, server):
        """Review round 3: once the backfill unit is off, a code the refresh can't take (a
        publication's worth of new chapters) degrades the run rather than going quiet."""
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        rcw.currency = "December 20, 2026"
        rcw.titles["15"].update(
            {"15.150": [("15.150.010", "A.")], "15.160": [("15.160.010", "B.")]}
        )
        rcw.titles["9A"]["9A.08"] = [("9A.08.010", "C.")]
        rcw.publish(server)
        await _refresh(tmp_path, cap=5)  # probes, root, both title listings: 3 new chapters seen
        summary = await _refresh(tmp_path, backfill_limit=2)
        assert summary.codes["rcw"]["deferred"] == DEFERRED_TO_BACKFILL
        assert summary.codes["rcw"]["stranded"] is True
        assert summary.degraded

    async def test_one_unreadable_root_does_not_hand_the_code_back(self, tmp_path, server):
        """Review round 3: the count reads the newest root that reads; an error page answered
        once is asked again, not a reason to defer."""
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        root = "https://lawfilesext.leg.wa.gov/Law/RCW/"
        good = server.files[root].body
        rcw.currency = "December 20, 2026"
        rcw.publish(server)
        server.files[root].body = b"<html>Server Error</html>"
        first = await _refresh(tmp_path)
        assert first.codes["rcw"]["unreadable"]
        server.files[root].body = good
        server.requests.clear()
        second = await _refresh(tmp_path)
        assert second.codes["rcw"]["deferred"] is None
        assert "/Law/RCW/" in server.paths()
        assert second.codes["rcw"]["complete"] is True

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
        monkeypatch.setattr(snapshot_module, "PROVEN_DIRECTORY_DATES", frozenset({"rcw"}))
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


class TestSweepOrder:
    """#792: a publication overwrites the WAC within two weeks, as little as one, where the RCW
    stands for months. At 600 a night the WAC's sweep takes six nights and the RCW's five."""

    async def test_the_wac_is_swept_first_when_both_codes_move(self, tmp_path, server) -> None:
        rcw, wac = small_rcw(), small_wac()
        rcw.publish(server)
        wac.publish(server)
        await _backfill(tmp_path)
        rcw.currency = wac.currency = "December 23, 2026"
        rcw.publish(server)
        wac.publish(server)
        server.requests.clear()
        summary = await _refresh(tmp_path, cap=7)  # both probes, and the WAC's five
        assert [p for p in server.paths()[2:] if "/WAC/" not in p] == []
        assert summary.codes["wac"]["complete"] is True
        assert summary.codes["rcw"]["complete"] is False
        assert (await _refresh(tmp_path)).codes["rcw"]["complete"] is True

    async def test_the_order_codes_are_named_in_does_not_matter(self, tmp_path, published) -> None:
        await _backfill(tmp_path, cap=4, codes=(STATUTE, CODE))
        assert [p for p in published.paths()[2:] if "/WAC/" not in p] == []


class TestCalendar:
    """#792: the freeze's hold and the overdue alarm, from the WAC's calendar."""

    @pytest.fixture(autouse=True)
    def _calendar(self, monkeypatch) -> None:
        monkeypatch.setattr(raw_harvest_module, "HOLDS", HOLDS)
        monkeypatch.setattr(raw_harvest_module, "overdue_wac_update", overdue_wac_update)

    @staticmethod
    async def _held_since(root, server, currency: str) -> FakeCode:
        """Both codes harvested whole on 2026-12-24, the WAC current to ``currency``."""
        small_rcw().publish(server)
        wac = small_wac()
        wac.currency = currency
        wac.publish(server)
        landed = datetime(2026, 12, 24, 12, 15, tzinfo=UTC)
        await _backfill(root, now=lambda: landed, recorded_at=lambda: landed)
        return wac

    @staticmethod
    async def _night(root, day: datetime, **kwargs):
        """The nightly's refresh on ``day``, recorded then."""
        return await _refresh(root, now=lambda: day, recorded_at=lambda: day, **kwargs)

    @pytest.mark.parametrize("day,held", [(7, False), (8, True), (14, True), (15, False)])
    async def test_the_freeze_lists_and_does_not_sweep(self, tmp_path, server, day, held) -> None:
        """No new snapshot completes in the freeze, its last day included. The titles are still
        listed: the section-text harvest learns from them what to copy before it is overwritten."""
        wac = await self._held_since(tmp_path, server, "December 2, 2026")
        wac.currency = "December 23, 2026"
        wac.publish(server)
        server.requests.clear()
        summary = await self._night(tmp_path, datetime(2027, 1, day, 8, 0, tzinfo=UTC))
        out = summary.codes["wac"]
        assert out["probe"] == "ok"
        assert out["currency_date"] == "2026-12-23"
        assert out["deferred"] == ("only listed until 2027-01-14" if held else None)
        assert out["complete"] is not held
        assert "/Law/WAC/WAC  314  TITLE/" in server.paths()
        assert [p for p in server.paths() if p.endswith(".htm")] == [] or not held
        assert summary.requests == (2 + 2 if held else 2 + 5)
        assert not summary.degraded

    async def test_the_sweep_goes_on_from_the_holds_listings(self, tmp_path, server) -> None:
        wac = await self._held_since(tmp_path, server, "December 2, 2026")
        wac.currency = "December 23, 2026"
        wac.publish(server)
        await self._night(tmp_path, datetime(2027, 1, 13, 8, 0, tzinfo=UTC))
        assert (
            await self._night(tmp_path, datetime(2027, 1, 14, 8, 0, tzinfo=UTC))
        ).requests == 2  # listed once
        after = await self._night(tmp_path, datetime(2027, 1, 15, 8, 0, tzinfo=UTC))
        assert after.requests == 2 + 3  # the digests
        assert after.codes["wac"]["complete"] is True

    async def test_a_hold_leaves_the_backfills_work_to_it(self, tmp_path, published) -> None:
        """Nothing is listed for a code the backfill unit still owns."""
        summary = await self._night(tmp_path, datetime(2027, 1, 9, 8, 0, tzinfo=UTC))
        assert summary.codes["wac"]["deferred"] == DEFERRED_TO_BACKFILL
        assert summary.requests == 2

    async def test_a_hold_does_not_stop_the_backfill_unit(self, tmp_path, published) -> None:
        """Its timer is enabled by hand, for an approved window."""
        frozen = datetime(2027, 1, 9, 12, 15, tzinfo=UTC)
        summary = await _backfill(tmp_path, now=lambda: frozen, recorded_at=lambda: frozen)
        assert summary.codes["wac"]["complete"] is True

    async def test_an_update_a_week_late_degrades_every_night(self, tmp_path, server, caplog):
        await self._held_since(tmp_path, server, "December 2, 2026")
        on_time = await self._night(tmp_path, datetime(2027, 1, 19, 8, 0, tzinfo=UTC))
        assert on_time.codes["wac"]["overdue"] is None
        assert not on_time.degraded
        for day in (20, 21):
            late = await self._night(tmp_path, datetime(2027, 1, day, 8, 0, tzinfo=UTC))
            assert late.codes["wac"]["overdue"] == "2027-01-13"
            assert late.codes["rcw"]["overdue"] is None  # no calendar of its own
            assert late.degraded
        assert "ocrfiles_publication_overdue" in caplog.text

    async def test_the_late_update_ends_it(self, tmp_path, server) -> None:
        wac = await self._held_since(tmp_path, server, "December 2, 2026")
        wac.currency = "December 23, 2026"
        wac.publish(server)
        summary = await self._night(tmp_path, datetime(2027, 1, 21, 8, 0, tzinfo=UTC))
        assert summary.codes["wac"]["overdue"] is None
        assert not summary.degraded

    async def test_the_day_is_olympias(self, tmp_path, server) -> None:
        """05:00 UTC on the 20th is still the 19th in Olympia."""
        await self._held_since(tmp_path, server, "December 2, 2026")
        summary = await self._night(tmp_path, datetime(2027, 1, 20, 5, 0, tzinfo=UTC))
        assert summary.codes["wac"]["overdue"] is None


class TestDailyCap:
    """Review round 2: the approved cap is a day's requests to the host, both codes and both
    modes together, read from the manifests (so a restore keeps it)."""

    async def test_a_run_stops_at_the_days_cap(self, tmp_path, published) -> None:
        summary = await _backfill(tmp_path, daily_cap=6)
        assert summary.requests == 6
        assert summary.paused == "the 6-request daily cap is spent"
        assert summary.daily_used == 0  # before this run
        assert not summary.degraded

    async def test_a_later_run_that_day_gets_what_is_left(self, tmp_path, published) -> None:
        await _backfill(tmp_path, cap=8, codes=(STATUTE,))
        published.requests.clear()
        later = await _backfill(tmp_path, daily_cap=11)
        assert later.daily_used == 8
        assert later.requests == 3
        assert later.paused == "the 11-request daily cap is spent"
        spent = await _backfill(tmp_path, daily_cap=11)
        assert spent.requests == 0  # not even a probe
        assert len(published.requests) == 3

    async def test_every_request_counts_retries_included(self, tmp_path, published) -> None:
        """Review round 5: an entry records the requests it took, so a day that retried
        spends its cap as the host saw it."""
        configure_ocrfiles_backoff((0.0,))
        url = next(u for u in published.files if "15%20.%20140" in u and u.endswith(".htm"))
        published.files[url].fail_first = 1
        summary = await _backfill(tmp_path)
        assert summary.requests == 16
        digest = next(
            e for e in _entries(tmp_path, STATUTE) if e["resource_id"] == "rcw-digest:15.140"
        )
        assert digest["requests"] == 2
        again = await _backfill(tmp_path)
        assert again.daily_used == 16

    async def test_a_cap_reached_mid_retry_is_recorded_and_paused(self, tmp_path, published):
        configure_ocrfiles_backoff((0.0,))
        url = next(u for u in published.files if u.endswith("15%20%20%20TITLE.htm"))
        published.files[url].fail_first = 1  # the fifth request
        summary = await _backfill(tmp_path, codes=(STATUTE,), daily_cap=5)
        assert summary.requests == 5
        assert summary.paused == "the 5-request daily cap is spent"
        assert not summary.degraded
        [cut] = [
            e for e in _entries(tmp_path, STATUTE) if e["resource_id"] == "rcw-title-digest:15"
        ]
        assert cut["status"] == "err"
        assert cut["requests"] == 1
        assert (await _backfill(tmp_path, codes=(STATUTE,), daily_cap=5)).requests == 0

    async def test_a_new_day_has_its_whole_cap(self, tmp_path, published) -> None:
        await _backfill(tmp_path, daily_cap=6)
        summary = await _backfill(tmp_path, daily_cap=6, now=_later)
        assert summary.daily_used == 0
        assert summary.requests == 6

    async def test_the_cap_reads_the_other_codes_store_too(self, tmp_path, published) -> None:
        await _backfill(tmp_path, codes=(CODE,), daily_cap=100)  # 6 WAC requests
        summary = await _backfill(tmp_path, codes=(STATUTE,), daily_cap=10)
        assert summary.daily_used == 6
        assert summary.requests == 4


class TestFailures:
    async def test_a_failed_digest_is_recorded_counted_and_retried(self, tmp_path, published):
        url = next(u for u in published.files if "15%20.%20140" in u and u.endswith(".htm"))
        published.files[url].status = 500
        summary = await _backfill(tmp_path)
        out = summary.codes["rcw"]
        assert out["errors"] == 1
        assert out["error_ids"] == ["rcw-digest:15.140"]
        assert out["complete"] is False
        assert summary.degraded
        [err] = [e for e in _entries(tmp_path, STATUTE) if e["status"] == "err"]
        assert err["resource_id"] == "rcw-digest:15.140"
        assert "500" in err["error"]
        published.files[url].status = 200
        published.requests.clear()
        again = await _backfill(tmp_path)
        assert again.codes["rcw"]["complete"] is True
        assert [p for p in published.paths() if p.endswith(".htm")] == [
            "/Law/RCW/RCW  15  TITLE/RCW  15 . 140  CHAPTER/RCW  15 . 140  CHAPTER.htm"
        ]

    async def test_a_404_digest_settles_absent_on_the_second(self, tmp_path, published) -> None:
        """A digest the listing names but the server lacks (review finding 2): each 404
        degrades its run; a second, in a later run, settles it for the publication (round 2:
        never on one answer, which a burst of 404s could give a whole subtree)."""
        url = next(u for u in published.files if "15%20.%20140" in u and u.endswith(".htm"))
        del published.files[url]
        first = await _backfill(tmp_path)
        out = first.codes["rcw"]
        assert out["absent"] == ["rcw-digest:15.140"]
        assert out["errors"] == 0
        assert first.degraded
        assert out["complete"] is False
        second = await _backfill(tmp_path)
        assert second.codes["rcw"]["absent"] == ["rcw-digest:15.140"]
        assert second.degraded
        assert second.codes["rcw"]["complete"] is True
        assert second.codes["rcw"]["absent_held"] == ["rcw-digest:15.140"]
        published.requests.clear()
        quiet = await _refresh(tmp_path)
        assert quiet.requests == 2
        assert not quiet.degraded
        assert quiet.codes["rcw"]["absent"] == []
        assert quiet.codes["rcw"]["absent_held"] == ["rcw-digest:15.140"]

    async def test_a_settled_absence_is_not_never_fetched(self, tmp_path, published) -> None:
        """Review round 5: a digest settled absent isn't the backfill's to fetch, so it never
        strands a retired code."""
        url = next(u for u in published.files if "15%20.%20140" in u and u.endswith(".htm"))
        del published.files[url]
        await _backfill(tmp_path)
        await _backfill(tmp_path)
        summary = await _refresh(tmp_path, backfill_limit=0)
        assert summary.codes["rcw"]["deferred"] is None
        assert not summary.degraded

    async def test_a_200_that_is_no_digest_is_unreadable_and_asked_again(
        self, tmp_path, published
    ) -> None:
        """Review round 5: a maintenance page answered 200 confirms nothing."""
        url = next(u for u in published.files if "15%20.%20140" in u and u.endswith(".htm"))
        good = published.files[url].body
        published.files[url].body = b"<html><body>Service Unavailable</body></html>"
        first = await _backfill(tmp_path)
        out = first.codes["rcw"]
        assert any(u.startswith("rcw-digest:15.140") for u in out["unreadable"])
        assert first.degraded
        assert out["complete"] is False
        assert out["unparsed"] == ["rcw-digest:15.140"]
        [bad] = [e for e in _entries(tmp_path, STATUTE) if e["resource_id"] == "rcw-digest:15.140"]
        assert bad["status"] == "err"
        assert bad["sha256"]  # the bytes are kept
        # One unreadable answer is no fetch (review round 11): still the backfill's.
        refresh = await _refresh(tmp_path, backfill_limit=0)
        assert refresh.codes["rcw"]["deferred"] == DEFERRED_TO_BACKFILL
        published.files[url].body = good
        again = await _backfill(tmp_path)
        assert again.codes["rcw"]["complete"] is True
        assert again.codes["rcw"]["unparsed"] == []
        assert not again.degraded

    async def test_a_digest_cut_short_is_unreadable_not_a_shorter_chapter(
        self, tmp_path, published
    ) -> None:
        """A page the server hadn't finished writing still parses, short of its last sections:
        kept as the chapter, it would take them out of the published code."""
        url = next(u for u in published.files if "15%20.%20140" in u and u.endswith(".htm"))
        good = published.files[url].body
        published.files[url].body = good[: good.rindex(b"</table>")]
        first = await _backfill(tmp_path)
        assert first.codes["rcw"]["unparsed"] == ["rcw-digest:15.140"]
        assert first.codes["rcw"]["complete"] is False
        [bad] = [e for e in _entries(tmp_path, STATUTE) if e["resource_id"] == "rcw-digest:15.140"]
        assert (bad["status"], bad["error"]) == ("err", "a digest cut short")
        published.files[url].body = good
        again = await _backfill(tmp_path)
        assert again.codes["rcw"]["complete"] is True

    async def test_a_page_that_never_reads_as_a_digest_is_loud_but_holds_nothing(
        self, tmp_path, published
    ) -> None:
        """Review rounds 8 to 10, the spec's rule (§ How the gates apply): a chapter whose
        answers don't read is counted and degrades every run, asked again each time; after two
        runs it holds the snapshot incomplete no longer, nor strands a retired code."""
        url = next(u for u in published.files if "15%20.%20140" in u and u.endswith(".htm"))
        published.files[url].body = b"<html><body>Reserved.</body></html>"
        first = await _backfill(tmp_path)
        assert first.degraded
        assert first.codes["rcw"]["complete"] is False  # one answer could be a maintenance page
        assert first.codes["rcw"]["unparsed"] == ["rcw-digest:15.140"]
        same_day = await _backfill(tmp_path)
        assert same_day.codes["rcw"]["complete"] is False  # round 11: one day's outage is one
        published.requests.clear()
        second = await _backfill(tmp_path, recorded_at=lambda: _day(1))
        assert second.degraded
        assert second.codes["rcw"]["complete"] is True
        assert second.codes["rcw"]["unparsed"] == ["rcw-digest:15.140"]
        assert "15 . 140" in "".join(published.paths())  # asked again
        running = await _refresh(tmp_path, now=lambda: datetime.now(UTC))  # deferred: no ask
        assert running.requests == 2
        assert running.degraded  # still loud
        quiet = await _refresh(tmp_path, backfill_limit=0)
        assert quiet.codes["rcw"]["deferred"] is None
        assert quiet.codes["rcw"]["stranded"] is False
        assert quiet.degraded  # still loud: it is asked, and still no digest

    async def test_a_chapter_that_once_parsed_falls_back_after_two(self, tmp_path, server):
        """Review round 10, the spec (§ How the gates apply): parse failures never hold the
        rest; staging uses the chapter's newest wire that parses, and the failure is loud.
        One answer could be a maintenance page, so it takes two runs."""
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        rcw.currency = "December 20, 2026"
        rcw.publish(server)
        url = next(u for u in server.files if "15%20.%20140" in u and u.endswith(".htm"))
        server.files[url].body = b"<html><body>Service Unavailable</body></html>"
        for complete, day in ((False, 0), (False, 0), (True, 1)):
            summary = await _refresh(tmp_path, recorded_at=lambda d=day: _day(d))
            assert summary.degraded
            assert summary.codes["rcw"]["unparsed"] == ["rcw-digest:15.140"]
            assert summary.codes["rcw"]["complete"] is complete

    async def test_a_title_digest_never_falls_back(self, tmp_path, published) -> None:
        """Review round 11: the spec's fall-back is a chapter's; a title digest that doesn't
        read stays outstanding, and loud."""
        url = next(u for u in published.files if u.endswith("15%20%20%20TITLE.htm"))
        published.files[url].body = b"<html><body>Reserved.</body></html>"
        for day in (0, 1, 2):
            summary = await _backfill(tmp_path, recorded_at=lambda d=day: _day(d))
            assert summary.degraded
            assert summary.codes["rcw"]["complete"] is False
            assert summary.codes["rcw"]["unparsed"] == ["rcw-title-digest:15"]

    async def test_one_404_then_the_file_is_no_absence(self, tmp_path, published) -> None:
        url = next(u for u in published.files if "15%20.%20140" in u and u.endswith(".htm"))
        held = published.files.pop(url)
        await _backfill(tmp_path)
        published.files[url] = held
        again = await _backfill(tmp_path)
        assert again.codes["rcw"]["complete"] is True
        assert again.codes["rcw"]["absent_held"] == []
        assert not again.degraded

    async def test_an_absent_digest_is_asked_again_at_the_next_publication(
        self, tmp_path, server
    ) -> None:
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        url = next(u for u in server.files if "15%20.%20140" in u and u.endswith(".htm"))
        del server.files[url]
        await _backfill(tmp_path)
        await _backfill(tmp_path)
        rcw.currency = "December 20, 2026"
        rcw.publish(server)  # the digest is back
        summary = await _refresh(tmp_path)
        assert summary.codes["rcw"]["new"] == 1
        assert summary.codes["rcw"]["absent_held"] == []

    async def test_a_root_listing_no_titles_is_unreadable(self, tmp_path, server) -> None:
        """Review finding 4: a root that parses but names no title is no complete code, on
        any number of answers."""
        FakeCode("RCW", "December 9, 2026", {}).publish(server)
        small_wac().publish(server)
        for _ in range(2):
            summary = await _backfill(tmp_path, codes=(STATUTE,))
            out = summary.codes["rcw"]
            assert out["unreadable"]
            assert summary.degraded
            assert out["complete"] is False
            assert out["outstanding"] is None
        small_rcw().publish(server)
        server.requests.clear()
        again = await _backfill(tmp_path, codes=(STATUTE,))
        assert "/Law/RCW/" in server.paths()  # asked again, not held
        assert again.codes["rcw"]["complete"] is True

    async def test_an_empty_title_is_unreadable_until_it_says_so_twice(
        self, tmp_path, published
    ) -> None:
        """An empty title listing is asked again; the same empty bytes a second time are a
        title with nothing in it (a repealed one), not a fault (review round 2)."""
        url = next(u for u in published.files if u.endswith("9A%20%20TITLE/"))
        published.files[url].body = empty_listing("/Law/RCW/RCW  9A  TITLE/")
        first = await _backfill(tmp_path, codes=(STATUTE,))
        assert first.codes["rcw"]["unreadable"]
        assert first.codes["rcw"]["complete"] is False
        second = await _backfill(tmp_path, codes=(STATUTE,))
        assert not second.degraded
        assert second.codes["rcw"]["empty_titles"] == ["9A"]
        assert second.codes["rcw"]["complete"] is True

    async def test_a_once_empty_title_is_not_known_empty(self, tmp_path, server) -> None:
        """Review round 6: only bytes once answered twice in a row are a known empty title;
        a title that blinked empty once and then listed its chapters is asked again."""
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        url = next(u for u in server.files if u.endswith("15%20%20TITLE/"))
        good = server.files[url].body
        server.files[url].body = empty_listing("/Law/RCW/RCW  15  TITLE/")
        await _backfill(tmp_path, codes=(STATUTE,))
        server.files[url].body = good
        await _backfill(tmp_path, codes=(STATUTE,))
        rcw.currency = "December 20, 2026"
        rcw.publish(server)
        server.files[url].body = empty_listing("/Law/RCW/RCW  15  TITLE/")
        summary = await _refresh(tmp_path, codes=(STATUTE,), backfill_limit=1000)
        assert summary.codes["rcw"]["unreadable"]
        assert summary.codes["rcw"]["empty_titles"] == []
        assert summary.codes["rcw"]["complete"] is False

    async def test_an_old_empty_pair_vouches_for_nothing_later(self, tmp_path, server) -> None:
        """Review round 7: empty twice, then chapters, then empty once: the newest two answers
        decide, so the old pair doesn't make the blink a known empty title."""
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        url = next(u for u in server.files if u.endswith("15%20%20TITLE/"))
        good = server.files[url].body
        empty = empty_listing("/Law/RCW/RCW  15  TITLE/")
        server.files[url].body = empty
        await _backfill(tmp_path, codes=(STATUTE,))
        await _backfill(tmp_path, codes=(STATUTE,))  # empty twice: known empty
        rcw.currency = "December 20, 2026"
        rcw.publish(server)  # the chapters are listed again
        await _refresh(tmp_path, codes=(STATUTE,), backfill_limit=1000)
        rcw.currency = "December 30, 2026"
        rcw.publish(server)
        server.files[url].body = empty
        summary = await _refresh(tmp_path, codes=(STATUTE,), backfill_limit=1000)
        assert summary.codes["rcw"]["unreadable"]
        assert summary.codes["rcw"]["empty_titles"] == []
        assert good

    async def test_a_known_empty_title_reads_at_once_at_the_next_publication(
        self, tmp_path, server
    ) -> None:
        """Review round 5: bytes once accepted as empty are accepted again, so a repealed
        title doesn't degrade a run at every publication."""
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        url = next(u for u in server.files if u.endswith("9A%20%20TITLE/"))
        server.files[url].body = empty_listing("/Law/RCW/RCW  9A  TITLE/")
        await _backfill(tmp_path, codes=(STATUTE,))
        await _backfill(tmp_path, codes=(STATUTE,))
        rcw.currency = "December 20, 2026"
        rcw.publish(server)
        server.files[url].body = empty_listing("/Law/RCW/RCW  9A  TITLE/")
        summary = await _refresh(tmp_path, codes=(STATUTE,), backfill_limit=1000)
        assert summary.codes["rcw"]["unreadable"] == []
        assert not summary.degraded
        assert summary.codes["rcw"]["empty_titles"] == ["9A"]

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
        published.files[PUBLISH_RCW].body = b"<html>maintenance</html>"
        summary = await _backfill(tmp_path)
        assert summary.codes["rcw"]["probe"] == "unreadable"
        assert summary.degraded

    async def test_an_unreadable_probe_is_asked_in_full_until_it_reads(self, tmp_path, published):
        """Review finding 1: the held wire's validators would turn tomorrow's same bad answer
        into a quiet 304; an unreadable held wire is asked for unconditionally."""
        good = published.files[PUBLISH_RCW].body
        published.files[PUBLISH_RCW].body = b"<html>maintenance</html>"
        await _backfill(tmp_path)
        published.requests.clear()
        again = await _backfill(tmp_path)
        assert again.codes["rcw"]["probe"] == "unreadable"
        assert again.degraded
        rcw_probe = next(r for r in published.requests if r.url.path.endswith("RcwPublishInfo.xml"))
        assert "if-none-match" not in rcw_probe.headers
        published.files[PUBLISH_RCW].body = good
        healed = await _backfill(tmp_path)
        assert healed.codes["rcw"]["probe"] == "ok"
        assert healed.codes["rcw"]["complete"] is True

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


def test_the_ledger_slug_is_stable() -> None:
    assert raw_harvest_module.JOB_SLUG == "ocrfiles-raw-harvest"
