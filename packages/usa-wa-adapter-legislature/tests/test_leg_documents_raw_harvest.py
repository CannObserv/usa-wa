"""The directories' and day-one journals' raw harvest and its monthly re-check (#648)."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx

from clearinghouse_core import raw_integrity
from clearinghouse_core.job import EXIT_CONFIG, EXIT_DEGRADED, EXIT_OK
from clearinghouse_core.rawstore import PROVENANCE_FETCHED, PROVENANCE_KEY, RawStore
from clearinghouse_core.testing import patch_job_runtime
from usa_wa_adapter_legislature.leg_documents import raw_harvest as raw_harvest_module
from usa_wa_adapter_legislature.leg_documents.coverage import DIRECTORY, JOURNAL
from usa_wa_adapter_legislature.leg_documents.raw_harvest import (
    JOB_SLUG,
    default_journal_years,
    harvest_leg_documents_raw,
)
from usa_wa_adapter_legislature.leg_documents.resources import parse_resource_id

TODAY = date(2026, 12, 1)
LEG = "https://leg.wa.gov"
[DIRECTORY_INDEX] = DIRECTORY.index_urls
HOUSE_INDEX, SENATE_INDEX = JOURNAL.index_urls

D1929 = f"{LEG}/media/ciafahjr/1929-telephone-directory.pdf"
D1937 = f"{LEG}/media/d2xdwqpq/1937-telphone-directory.pdf"
SJ_NOW = f"{LEG}/media/2mzngh1i/sj_25_001.pdf"
HJ_NOW = f"{LEG}/media/htfplhwl/hj_25_001.pdf"
SJ_JAN15 = f"{LEG}/media/uvyisxpn/sj_25_001.pdf"

BODIES = {
    D1929: b"%PDF-1.4 1929 directory",
    D1937: b"%PDF-1.4 1937 directory",
    SJ_NOW: b"%PDF-1.7 sj_25_001 september issue",
    HJ_NOW: b"%PDF-1.7 hj_25_001 october issue",
    SJ_JAN15: b"%PDF-1.7 sj_25_001 january 15 issue",
}


def _sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _directory_page(*urls: str) -> str:
    items = "".join(
        f'<li><a href="{u.removeprefix(LEG)}">Edition <span>(PDF 1 MB)</span></a></li>'
        for u in urls
    )
    pictorial = '<li><a href="/media/x/68th-session-2023.pdf">2023 Pictorial</a></li>'
    return f"<ul>{items}{pictorial}</ul>"


def _chamber_page(index: str, *years: int) -> str:
    path = index.removeprefix(LEG)
    return "".join(f'<a href="{path}{y}/">{y} journals</a>' for y in years)


def _year_page(*urls: str) -> str:
    return "".join(
        f'<tr><td><a href="{u.removeprefix(LEG)}">Open/Download</a></td></tr>' for u in urls
    )


def _site(
    *,
    directories: tuple[str, ...] = (D1929, D1937),
    house: tuple[str, ...] = (HJ_NOW,),
    senate: tuple[str, ...] = (SJ_NOW,),
    years: tuple[int, ...] = (2026, 2025, 2024),
    bodies: dict[str, bytes] | None = None,
) -> dict[str, respx.Route]:
    """Mock the whole site under ``respx``; returns each document's route by URL."""
    respx.get(DIRECTORY_INDEX).mock(
        return_value=httpx.Response(200, text=_directory_page(*directories))
    )
    for index, docs in ((HOUSE_INDEX, house), (SENATE_INDEX, senate)):
        respx.get(index).mock(return_value=httpx.Response(200, text=_chamber_page(index, *years)))
        for year in years:
            listed = docs if year == 2025 else ()
            respx.get(f"{index}{year}/").mock(
                return_value=httpx.Response(200, text=_year_page(*listed))
            )
    routes = {}
    for url, body in (bodies or BODIES).items():
        routes[url] = respx.get(url).mock(
            return_value=httpx.Response(
                200, content=body, headers={"content-type": "application/pdf"}
            )
        )
    return routes


def _entries(root: Path, slug: str) -> list[dict]:
    store = RawStore(root, slug)
    return [e for p in store.manifest_paths() for e in json.loads(p.read_text())["entries"]]


def _tree(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}


class TestFirstRun:
    @respx.mock
    async def test_archives_every_edition_and_both_day_ones(self, tmp_path) -> None:
        _site()
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY)
        assert not summary.degraded
        directories = _entries(tmp_path, DIRECTORY.slug)
        assert sorted(e["resource_id"] for e in directories) == sorted(
            [
                f"legdir:1929-telephone-directory:{_sha(BODIES[D1929])[:12]}",
                f"legdir:1937-telphone-directory:{_sha(BODIES[D1937])[:12]}",
            ]
        )
        journals = {e["resource_id"]: e for e in _entries(tmp_path, JOURNAL.slug)}
        assert set(journals) == {
            f"legjournal:sj_25_001:{_sha(BODIES[SJ_NOW])[:12]}",
            f"legjournal:hj_25_001:{_sha(BODIES[HJ_NOW])[:12]}",
        }
        assert summary.feeds["directory"]["new"] == 2
        assert summary.feeds["journal"]["new"] == 2
        assert len(summary.new_resources) == 4

    @respx.mock
    async def test_each_entry_says_how_it_was_found(self, tmp_path) -> None:
        _site()
        await harvest_leg_documents_raw(tmp_path, today=TODAY)
        [entry] = [e for e in _entries(tmp_path, DIRECTORY.slug) if e["url"] == D1929]
        assert entry[PROVENANCE_KEY] == PROVENANCE_FETCHED
        assert entry["route"] == "index"
        assert entry["index_url"] == DIRECTORY_INDEX
        assert entry["label"] == "Edition"
        assert entry["sha256"] == _sha(BODIES[D1929])
        [sj] = [e for e in _entries(tmp_path, JOURNAL.slug) if e["url"] == SJ_NOW]
        assert sj["index_url"] == f"{SENATE_INDEX}2025/"

    @respx.mock
    def test_the_store_passes_the_integrity_sweep(self, tmp_path, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        _site()
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: TODAY)
        assert raw_harvest_module.main(["--root", str(tmp_path)]) == EXIT_OK
        assert (
            raw_integrity.main(["--root", str(tmp_path), "--expect-objects", "--json"]) == EXIT_OK
        )


class TestReRun:
    @respx.mock
    async def test_a_rerun_writes_nothing_and_fetches_no_document(self, tmp_path) -> None:
        routes = _site()
        await harvest_leg_documents_raw(tmp_path, today=TODAY)
        before = _tree(tmp_path)
        latest = (tmp_path / DIRECTORY.slug / "latest.json").read_text()
        calls = {url: route.call_count for url, route in routes.items()}

        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY)

        assert _tree(tmp_path) == before
        assert (tmp_path / DIRECTORY.slug / "latest.json").read_text() == latest
        assert {url: route.call_count for url, route in routes.items()} == calls
        assert summary.new_resources == []
        assert summary.feeds["directory"]["unchanged"] == 2
        assert summary.feeds["journal"]["unchanged"] == 2
        assert not summary.degraded

    @respx.mock
    async def test_a_reissue_is_a_new_resource_and_the_old_one_stays(self, tmp_path) -> None:
        """New bytes under a new media key, same document: a second resource, no overwrite."""
        _site(senate=(SJ_JAN15,))
        await harvest_leg_documents_raw(tmp_path, today=TODAY)
        respx.reset()
        _site(senate=(SJ_NOW,))
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY)

        sj = sorted(
            e["resource_id"]
            for e in _entries(tmp_path, JOURNAL.slug)
            if "sj_25_001" in e["resource_id"]
        )
        assert sj == sorted(
            [
                f"legjournal:sj_25_001:{_sha(BODIES[SJ_JAN15])[:12]}",
                f"legjournal:sj_25_001:{_sha(BODIES[SJ_NOW])[:12]}",
            ]
        )
        assert summary.new_resources == [f"legjournal:sj_25_001:{_sha(BODIES[SJ_NOW])[:12]}"]
        store = RawStore(tmp_path, JOURNAL.slug)
        assert store.object_path(_sha(BODIES[SJ_JAN15])).read_bytes() == BODIES[SJ_JAN15]

    @respx.mock
    async def test_the_same_bytes_under_a_new_key_are_recorded_once_then_quiet(
        self, tmp_path
    ) -> None:
        """A re-keyed upload of held bytes: no new resource, no new object, and the next run
        knows the new URL, so it fetches nothing."""
        _site()
        await harvest_leg_documents_raw(tmp_path, today=TODAY)
        moved = f"{LEG}/media/zzzzzzzz/1929-telephone-directory.pdf"
        respx.reset()
        routes = _site(directories=(moved, D1937), bodies={**BODIES, moved: BODIES[D1929]})
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY)
        assert summary.new_resources == []
        assert summary.feeds["directory"]["rekeyed"] == 1
        rids = {e["resource_id"] for e in _entries(tmp_path, DIRECTORY.slug)}
        assert len(rids) == 2

        before = _tree(tmp_path)
        await harvest_leg_documents_raw(tmp_path, today=TODAY)
        assert routes[moved].call_count == 1
        assert _tree(tmp_path) == before

    @respx.mock
    async def test_refetch_re_gets_everything_and_writes_nothing_when_unchanged(
        self, tmp_path
    ) -> None:
        routes = _site()
        await harvest_leg_documents_raw(tmp_path, today=TODAY)
        before = _tree(tmp_path)
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY, refetch=True)
        assert all(route.call_count == 2 for url, route in routes.items() if url != SJ_JAN15)
        assert _tree(tmp_path) == before
        assert summary.feeds["directory"]["unchanged"] == 2

    @respx.mock
    async def test_refetch_catches_bytes_replaced_in_place(self, tmp_path) -> None:
        _site()
        await harvest_leg_documents_raw(tmp_path, today=TODAY)
        respx.reset()
        _site(bodies={**BODIES, D1929: b"%PDF-1.4 1929 replaced in place"})
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY, refetch=True)
        assert summary.new_resources == [
            f"legdir:1929-telephone-directory:{_sha(b'%PDF-1.4 1929 replaced in place')[:12]}"
        ]


class TestStatedUrls:
    @respx.mock
    async def test_an_issue_the_index_no_longer_lists_is_fetched_by_its_url(self, tmp_path) -> None:
        _site()
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY, stated_urls=[SJ_JAN15])
        [entry] = [e for e in _entries(tmp_path, JOURNAL.slug) if e["url"] == SJ_JAN15]
        assert entry["route"] == "stated-url"
        assert entry[PROVENANCE_KEY] == PROVENANCE_FETCHED
        assert "index_url" not in entry
        assert parse_resource_id(entry["resource_id"]).stem == "sj_25_001"
        assert summary.feeds["journal"]["new"] == 3

    @respx.mock
    async def test_an_http_stated_url_meets_the_recorded_href(self, tmp_path) -> None:
        """CR 10: the http spelling of a held href fetches nothing."""
        routes = _site()
        await harvest_leg_documents_raw(tmp_path, today=TODAY)
        http = SJ_NOW.replace("https://", "http://")
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY, stated_urls=[http])
        assert routes[SJ_NOW].call_count == 1
        assert summary.new_resources == []

    @respx.mock
    async def test_a_stated_url_is_fetched_once(self, tmp_path) -> None:
        routes = _site()
        await harvest_leg_documents_raw(tmp_path, today=TODAY, stated_urls=[SJ_JAN15])
        await harvest_leg_documents_raw(tmp_path, today=TODAY, stated_urls=[SJ_JAN15])
        assert routes[SJ_JAN15].call_count == 1

    async def test_a_url_off_the_feeds_shapes_is_refused_before_any_request(self, tmp_path) -> None:
        with pytest.raises(ValueError):
            await harvest_leg_documents_raw(
                tmp_path, today=TODAY, stated_urls=[f"{LEG}/media/gs1fmnen/sj_25_002.pdf"]
            )
        assert not tmp_path.joinpath(JOURNAL.slug).exists()

    async def test_a_url_for_a_feed_not_selected_is_refused(self, tmp_path) -> None:
        with pytest.raises(ValueError):
            await harvest_leg_documents_raw(
                tmp_path, feeds=(DIRECTORY,), today=TODAY, stated_urls=[SJ_JAN15]
            )


class TestOperatorConditions:
    @respx.mock
    async def test_an_unreadable_index_degrades_and_the_other_feed_still_runs(
        self, tmp_path
    ) -> None:
        _site()
        respx.get(DIRECTORY_INDEX).mock(return_value=httpx.Response(200, text="<html>moved</html>"))
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY)
        assert summary.degraded
        assert "UnreadableIndex" in summary.feeds["directory"]["unreadable"]
        assert summary.feeds["journal"]["new"] == 2

    @respx.mock
    async def test_a_failed_index_request_degrades(self, tmp_path) -> None:
        _site()
        respx.get(SENATE_INDEX).mock(return_value=httpx.Response(503))
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY)
        assert summary.degraded
        assert "503" in summary.feeds["journal"]["unreadable"]

    @respx.mock
    async def test_one_chamber_page_failing_keeps_the_other_chambers_issue(self, tmp_path) -> None:
        """CR 3: a failure is contained per page, not per feed."""
        _site()
        respx.get(HOUSE_INDEX).mock(return_value=httpx.Response(503))
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY)
        assert summary.degraded
        assert HOUSE_INDEX in summary.feeds["journal"]["unreadable"]
        assert summary.new_resources[-1].startswith("legjournal:sj_25_001:")
        assert summary.feeds["journal"]["new"] == 1

    @respx.mock
    async def test_a_failed_year_page_is_contained(self, tmp_path) -> None:
        _site()
        respx.get(f"{SENATE_INDEX}2025/").mock(return_value=httpx.Response(500))
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY)
        assert f"{SENATE_INDEX}2025/" in summary.feeds["journal"]["unreadable"]
        assert summary.feeds["journal"]["new"] == 1
        assert summary.feeds["journal"]["vanished"] is False

    @respx.mock
    async def test_a_failed_document_is_contained_and_fetched_next_run(self, tmp_path) -> None:
        routes = _site()
        routes[D1937].mock(return_value=httpx.Response(500))
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY)
        assert summary.degraded
        assert D1937 in summary.feeds["directory"]["unreadable"]
        assert summary.feeds["directory"]["new"] == 1

        routes[D1937].mock(return_value=httpx.Response(200, content=BODIES[D1937]))
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY)
        assert not summary.degraded
        assert summary.feeds["directory"]["new"] == 1
        assert routes[D1929].call_count == 1

    @respx.mock
    async def test_an_oddly_named_edition_is_archived_and_the_journals_still_run(
        self, tmp_path
    ) -> None:
        """CR 1: a filename outside the id alphabet must not stall the run."""
        odd = f"{LEG}/media/qqqqqqqq/2027-28%20Directory%20(Rev).pdf"
        _site(directories=(odd,), bodies={**BODIES, odd: b"%PDF-1.7 odd name"})
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY)
        assert not summary.degraded
        assert f"legdir:2027-28-directory-rev:{_sha(b'%PDF-1.7 odd name')[:12]}" in (
            summary.new_resources
        )
        assert summary.feeds["journal"]["new"] == 2

    @respx.mock
    async def test_a_body_that_is_not_a_pdf_is_refused(self, tmp_path) -> None:
        """A 200 carrying the CMS's HTML error page is not an edition."""
        routes = _site()
        routes[D1929].mock(return_value=httpx.Response(200, text="<html>Page not found</html>"))
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY)
        assert summary.degraded
        assert D1929 in summary.feeds["directory"]["unreadable"]
        assert all(e["url"] != D1929 for e in _entries(tmp_path, DIRECTORY.slug))

    @respx.mock
    async def test_day_one_not_yet_posted_is_pending_not_an_alert(self, tmp_path) -> None:
        """2027's page exists before its first journal is."""
        _site(years=(2027, 2026, 2025))
        summary = await harvest_leg_documents_raw(tmp_path, today=date(2027, 1, 5))
        assert not summary.degraded
        assert summary.feeds["journal"]["pending"] == [
            "2027:house-daily-journals",
            "2027:senate-daily-journals",
        ]

    @respx.mock
    async def test_journals_vanishing_from_every_page_degrades(self, tmp_path) -> None:
        _site()
        await harvest_leg_documents_raw(tmp_path, today=TODAY)
        respx.reset()
        _site(house=(), senate=())
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY)
        assert summary.feeds["journal"]["vanished"] is True
        assert summary.degraded


class TestVanishedIsScopedToTheYearsAsked:
    """CR 2: a by-hand run for a year with no day one isn't the 2025 journals vanishing."""

    @respx.mock
    async def test_a_year_without_day_one_is_pending_not_vanished(self, tmp_path) -> None:
        _site()
        await harvest_leg_documents_raw(tmp_path, today=TODAY)
        summary = await harvest_leg_documents_raw(
            tmp_path, feeds=(JOURNAL,), journal_years=[2024], today=TODAY
        )
        assert summary.feeds["journal"]["vanished"] is False
        assert not summary.degraded
        assert summary.feeds["journal"]["pending"] == [
            "2024:house-daily-journals",
            "2024:senate-daily-journals",
        ]

    @respx.mock
    async def test_the_years_asked_still_vanish(self, tmp_path) -> None:
        _site()
        await harvest_leg_documents_raw(tmp_path, today=TODAY)
        respx.reset()
        _site(house=(), senate=())
        summary = await harvest_leg_documents_raw(
            tmp_path, feeds=(JOURNAL,), journal_years=[2025], today=TODAY
        )
        assert summary.feeds["journal"]["vanished"] is True


class TestDryRun:
    @respx.mock
    async def test_fetches_and_writes_nothing(self, tmp_path) -> None:
        routes = _site()
        summary = await harvest_leg_documents_raw(tmp_path, today=TODAY, dry_run=True)
        assert routes[D1929].call_count == 1
        assert summary.feeds["directory"]["new"] == 2
        assert _tree(tmp_path) == set()


@pytest.mark.parametrize(
    ("today", "years"),
    [
        (date(2026, 12, 1), [2025]),
        (date(2027, 1, 11), [2025, 2027]),
        (date(2030, 6, 1), [2025, 2027, 2029]),
    ],
)
def test_default_journal_years_are_the_biennium_openings_to_date(today, years) -> None:
    assert default_journal_years(today) == years


class TestCli:
    @respx.mock
    def test_main_archives_and_exits_ok(self, tmp_path, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        _site()
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: TODAY)
        assert raw_harvest_module.main(["--root", str(tmp_path)]) == EXIT_OK
        assert len(_entries(tmp_path, DIRECTORY.slug)) == 2

    @respx.mock
    def test_feed_and_url_options(self, tmp_path, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        routes = _site()
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: TODAY)
        argv = ["--root", str(tmp_path), "--feed", "journal", "--url", SJ_JAN15]
        assert raw_harvest_module.main(argv) == EXIT_OK
        assert routes[D1929].call_count == 0
        assert routes[SJ_JAN15].call_count == 1

    def test_a_refused_url_is_a_config_error(self, tmp_path, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        argv = ["--root", str(tmp_path), "--url", "https://example.org/media/x/sj_25_001.pdf"]
        assert raw_harvest_module.main(argv) == EXIT_CONFIG

    @respx.mock
    def test_an_operator_condition_exits_degraded(self, tmp_path, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        _site()
        respx.get(DIRECTORY_INDEX).mock(return_value=httpx.Response(500))
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: TODAY)
        assert raw_harvest_module.main(["--root", str(tmp_path)]) == EXIT_DEGRADED

    @respx.mock
    def test_journal_year_overrides_the_default(self, tmp_path, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        _site()
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: TODAY)
        argv = ["--root", str(tmp_path), "--feed", "journal", "--journal-year", "2024"]
        assert raw_harvest_module.main(argv) == EXIT_OK
        assert _entries(tmp_path, JOURNAL.slug) == []

    def test_pause_seconds_sets_the_shared_limiter(self, tmp_path, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        seen: list[float] = []
        monkeypatch.setattr(raw_harvest_module, "configure_leg_rate_limit", seen.append)

        async def _quiet(_root, **_kwargs):
            return raw_harvest_module.LegDocumentsSummary(today=TODAY.isoformat())

        monkeypatch.setattr(raw_harvest_module, "harvest_leg_documents_raw", _quiet)
        assert raw_harvest_module.main(["--root", str(tmp_path), "--pause-seconds", "2"]) == EXIT_OK
        assert seen == [2.0]

    def test_the_job_slug(self) -> None:
        assert JOB_SLUG == "leg-documents-raw-harvest"
