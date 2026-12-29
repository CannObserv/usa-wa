"""The caucus Committee-on-Committees raw harvest and its daily re-check (#647)."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
import respx
import yaml
from caucus_email_fakes import (
    BODY_HTML,
    LIST_ADDRESS,
    MESSAGE_ID,
    RECIPIENT,
    SUBJECT,
    arc_key_txt,
    govdelivery_message,
    slate_email,
    with_trace,
)

from clearinghouse_core import raw_integrity
from clearinghouse_core.job import EXIT_CONFIG, EXIT_DEGRADED, EXIT_OK
from clearinghouse_core.rawstore import (
    PROVENANCE_FETCHED,
    PROVENANCE_INTERNET_ARCHIVE,
    PROVENANCE_KEY,
    PROVENANCE_OPERATOR_SUPPLIED,
    RAW_ROOT_ENV,
    RawStore,
)
from clearinghouse_core.testing import patch_job_runtime
from usa_wa_adapter_legislature.caucus import raw_harvest as raw_harvest_module
from usa_wa_adapter_legislature.caucus.archive_turns import (
    ALERT_AFTER_DAYS,
    BUSY,
    NOT_ASKED,
    READ,
    REFUSED,
)
from usa_wa_adapter_legislature.caucus.coverage import CAUCUSES, HDC, HRC, SDC, SRC
from usa_wa_adapter_legislature.caucus.raw_harvest import (
    JOB_SLUG,
    harvest_caucus_raw,
    ingest_caucus_email,
    ingest_caucus_file,
)
from usa_wa_adapter_legislature.caucus.resources import parse_coc_resource_id

REPO = Path(__file__).resolve().parents[3]
CASSETTE = REPO / "docs/research/cassettes/643/sdc_committee_membership_2027_pdf.yaml"
#: The 2027 proposal's digest as #643 recorded it on 2026-12-01.
SDC_2027_SHA = "39866ab3cefc5684c59f81c7d4a36157a0108e77e59e746d6a04853c726f5aa2"

TODAY = date(2026, 12, 1)
UPLOADS = f"{SDC.site}/wp-content/uploads"
SDC_2027 = f"{UPLOADS}/2026/11/StandingCommitteeMembership2027.pdf"
SRC_DOC = f"{SRC.site}/wp-content/uploads/2026/12/Final-List-Committee-on-Committee.pdf"
NOVEMBER = b"%PDF-1.7 november proposal"
JANUARY = b"%PDF-1.7 january changes"


@pytest.fixture(scope="module")
def sdc_2027_bytes() -> bytes:
    """The 2027 proposal's bytes, from the #643 cassette."""
    cassette = yaml.safe_load(CASSETTE.read_text())
    return cassette["interactions"][0]["response"]["body"]["string"]


def _media_entry(url: str, when: str = "2026-11-24T21:10:16") -> dict:
    return {
        "id": 1,
        "date": when,
        "date_gmt": when,
        "title": {"rendered": ""},
        "source_url": url,
        "mime_type": "application/pdf",
    }


def _rss(*items: tuple[str, str, str]) -> str:
    body = "".join(
        f"<item><title>{t}</title><link>{link}</link><pubDate>{d}</pubDate></item>"
        for t, link, d in items
    )
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{body}</channel></rss>'


OLD_CLIP = (
    "Friday, October 30",
    f"{HDC.site}/blog/2026/10/30/friday/",
    "Fri, 30 Oct 2026 18:00:00 +0000",
)
CDX_HEADER = ["timestamp", "original", "statuscode", "mimetype", "digest"]


class Sites:
    """respx routes for every index the harvest reads, each quiet until a test fills it."""

    def __init__(self, router: respx.Router) -> None:
        self.media: list[dict] = []
        self.feed_pages: list[str] = [_rss(OLD_CLIP)]
        self.cdx: dict[str, list[list[str]]] = {SRC.host: [], HRC.host: []}
        self.documents: dict[str, bytes] = {}
        self.media_route = router.get(host=SDC.host, path="/wp-json/wp/v2/media").mock(
            side_effect=lambda request: httpx.Response(
                200, json=self.media, headers={"x-wp-totalpages": "1"}
            )
        )
        self.feed_route = router.get(host=HDC.host, path="/feed/").mock(side_effect=self._feed)
        self.cdx_route = router.get(host="web.archive.org", path="/cdx/search/cdx").mock(
            side_effect=self._cdx
        )
        self.document_route = router.route(method="GET").mock(side_effect=self._document)

    def _feed(self, request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("paged", "1"))
        if page > len(self.feed_pages):
            return httpx.Response(404)
        return httpx.Response(200, text=self.feed_pages[page - 1])

    def _cdx(self, request: httpx.Request) -> httpx.Response:
        prefix = request.url.params["url"]
        host = prefix.split("/", 1)[0]
        rows = [r for r in self.cdx[host] if r[1].split("://", 1)[1].startswith(prefix)]
        return httpx.Response(200, json=[CDX_HEADER, *rows] if rows else [])

    def _document(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url not in self.documents:
            raise AssertionError(f"unexpected request: {url}")
        return httpx.Response(
            200,
            content=self.documents[url],
            headers={"content-type": "application/pdf", "last-modified": "Tue, 24 Nov 2026"},
        )

    def requested_hosts(self, router: respx.Router) -> set[str]:
        return {call.request.url.host for call in router.calls}


@pytest.fixture
def sites():
    with respx.mock(assert_all_called=False) as router:
        sites = Sites(router)
        sites.router = router
        yield sites


def _store(root, caucus=SDC) -> RawStore:
    return RawStore(root, caucus.slug)


def _manifest_entries(store: RawStore) -> list[dict]:
    return [
        entry
        for path in store.manifest_paths()
        for entry in json.loads(path.read_text())["entries"]
    ]


async def _harvest(root, **kwargs):
    kwargs.setdefault("today", TODAY)
    return await harvest_caucus_raw(root, **kwargs)


class TestSdc:
    async def test_the_2027_proposal_lands_with_the_643_digest(
        self, tmp_path, sites, sdc_2027_bytes
    ) -> None:
        """The acceptance: SDC's 2027 proposal in raw/, its digest the #643 cassette's."""
        sites.media = [_media_entry(SDC_2027)]
        sites.documents[SDC_2027] = sdc_2027_bytes

        summary = await _harvest(tmp_path, caucuses=(SDC,))

        store = _store(tmp_path)
        [(rid, entry)] = store.latest().items()
        assert entry["sha256"] == SDC_2027_SHA
        assert rid == (
            "coc:2027-28:2026-12-01:39866ab3cefc:"
            "wp-content/uploads/2026/11/StandingCommitteeMembership2027.pdf"
        )
        assert store.object_path(SDC_2027_SHA).read_bytes() == sdc_2027_bytes
        [manifest_entry] = _manifest_entries(store)
        assert manifest_entry["url"] == SDC_2027
        assert manifest_entry[PROVENANCE_KEY] == PROVENANCE_FETCHED
        assert manifest_entry["published"] == "2026-11-24"
        assert manifest_entry["last_modified"] == "Tue, 24 Nov 2026"
        assert summary.caucuses["sdc"]["new_revisions"] == 1
        assert summary.new_revisions == [rid]

    async def test_an_unchanged_document_writes_nothing(self, tmp_path, sites) -> None:
        """The daily re-check is quiet: same digest, no run, no manifest."""
        sites.media = [_media_entry(SDC_2027)]
        sites.documents[SDC_2027] = NOVEMBER
        await _harvest(tmp_path, caucuses=(SDC,))

        summary = await _harvest(tmp_path, caucuses=(SDC,), today=date(2026, 12, 2))

        assert len(_store(tmp_path).manifest_paths()) == 1
        assert summary.caucuses["sdc"]["new_revisions"] == 0
        assert summary.caucuses["sdc"]["unchanged"] == 1

    @pytest.mark.parametrize("revised_on", [date(2027, 1, 8), date(2026, 11, 24)])
    async def test_a_revision_in_place_is_a_new_resource_not_an_overwrite(
        self, tmp_path, sites, revised_on
    ) -> None:
        """The pinned acceptance: the January revision does not overwrite November, and
        both stay readable, even when both are seen on the same day."""
        sites.media = [_media_entry(SDC_2027)]
        sites.documents[SDC_2027] = NOVEMBER
        await _harvest(tmp_path, caucuses=(SDC,), today=date(2026, 11, 24))
        sites.documents[SDC_2027] = JANUARY

        summary = await _harvest(tmp_path, caucuses=(SDC,), today=revised_on)

        store = _store(tmp_path)
        latest = store.latest()
        assert len(latest) == 2
        by_sha = {
            parse_coc_resource_id(rid).sha12: store.object_path(entry["sha256"]).read_bytes()
            for rid, entry in latest.items()
        }
        assert by_sha == {
            hashlib.sha256(NOVEMBER).hexdigest()[:12]: NOVEMBER,
            hashlib.sha256(JANUARY).hexdigest()[:12]: JANUARY,
        }
        assert {parse_coc_resource_id(rid).document for rid in latest} == {
            "wp-content/uploads/2026/11/StandingCommitteeMembership2027.pdf"
        }
        assert summary.caucuses["sdc"]["new_revisions"] == 1

    async def test_a_revision_under_a_new_filename_keeps_both(self, tmp_path, sites) -> None:
        """SDC's 2025 pattern: the January changes went up as a second PDF."""
        january_url = f"{UPLOADS}/2027/01/2027-Cmtes_By-Cmte_January-Proposal.pdf"
        sites.media = [_media_entry(SDC_2027)]
        sites.documents[SDC_2027] = NOVEMBER
        await _harvest(tmp_path, caucuses=(SDC,))
        sites.media = [_media_entry(january_url, "2027-01-08T03:10:12"), _media_entry(SDC_2027)]
        sites.documents[january_url] = JANUARY

        await _harvest(tmp_path, caucuses=(SDC,), today=date(2027, 1, 8))

        documents = {parse_coc_resource_id(rid).document for rid in _store(tmp_path).latest()}
        assert len(documents) == 2

    async def test_a_new_revision_is_news_not_an_alert(self, tmp_path, sites, caplog) -> None:
        sites.media = [_media_entry(SDC_2027)]
        sites.documents[SDC_2027] = NOVEMBER
        with caplog.at_level(logging.INFO):
            await _harvest(tmp_path, caucuses=(SDC,))
        [record] = [r for r in caplog.records if r.message == "caucus_coc_new_revision"]
        assert record.levelno == logging.INFO

    async def test_a_dry_run_writes_nothing(self, tmp_path, sites) -> None:
        sites.media = [_media_entry(SDC_2027)]
        sites.documents[SDC_2027] = NOVEMBER

        summary = await _harvest(tmp_path, caucuses=(SDC,), dry_run=True)

        assert not (tmp_path / SDC.slug).exists()
        assert summary.caucuses["sdc"]["new_revisions"] == 1
        assert summary.dry_run


class TestHdc:
    def _post(self, slug: str, day: str) -> tuple[str, str, str]:
        return (
            "Rep. A elected chair of the B Committee",
            f"{HDC.site}/blog/2026/12/{day}/{slug}/",
            f"Thu, {day} Dec 2026 18:00:00 +0000",
        )

    async def test_the_feed_is_walked_back_to_the_window(self, tmp_path, sites) -> None:
        post = self._post("rep-a-elected-chair", "10")
        clip = ("Thursday, December 10", f"{HDC.site}/blog/2026/12/10/thursday/", post[2])
        sites.feed_pages = [_rss(clip, clip), _rss(post, clip), _rss(clip, OLD_CLIP)]
        sites.documents[post[1]] = b"<html>chair</html>"

        summary = await _harvest(tmp_path, caucuses=(HDC,))

        [entry] = _manifest_entries(_store(tmp_path, HDC))
        assert entry["url"] == post[1]
        assert entry["published"] == "2026-12-10"
        assert summary.caucuses["hdc"]["discovered"] == 1
        assert sites.feed_route.call_count == 3

    async def test_a_post_is_fetched_once(self, tmp_path, sites) -> None:
        """A post's HTML carries per-request noise, so a re-fetch would mint fake
        revisions: a known post is never fetched again."""
        post = self._post("rep-a-elected-chair", "10")
        sites.feed_pages = [_rss(post, OLD_CLIP)]
        sites.documents[post[1]] = b"<html>chair</html>"
        await _harvest(tmp_path, caucuses=(HDC,))
        sites.documents[post[1]] = b"<html>chair, with a new nonce</html>"

        summary = await _harvest(tmp_path, caucuses=(HDC,), today=date(2026, 12, 11))

        assert len(_store(tmp_path, HDC).latest()) == 1
        assert summary.caucuses["hdc"]["unchanged"] == 1
        posts = [c for c in sites.router.calls if c.request.url.path.startswith("/blog/")]
        assert len(posts) == 1

    async def test_no_announcements_yet_is_a_quiet_answer(self, tmp_path, sites) -> None:
        """The acceptance's other branch: the enumeration ran, found none, and says so."""
        summary = await _harvest(tmp_path, caucuses=(HDC,))

        assert summary.caucuses["hdc"]["discovered"] == 0
        assert summary.caucuses["hdc"]["unreadable"] is None
        assert summary.caucuses["hdc"]["vanished"] is False
        assert not (tmp_path / HDC.slug).exists()

    async def test_a_feed_that_never_reaches_the_window_is_unreadable(
        self, tmp_path, sites, monkeypatch
    ) -> None:
        monkeypatch.setattr(raw_harvest_module, "MAX_FEED_PAGES", 2)
        clip = ("Thursday", f"{HDC.site}/blog/2026/12/10/t/", "Thu, 10 Dec 2026 18:00:00 +0000")
        sites.feed_pages = [_rss(clip)] * 3

        summary = await _harvest(tmp_path, caucuses=(HDC,))

        assert "2 pages" in summary.caucuses["hdc"]["unreadable"]

    async def test_an_html_error_page_is_unreadable(self, tmp_path, sites) -> None:
        sites.feed_pages = ["<!DOCTYPE html><html><title>403 Access Forbidden</title></html>"]

        summary = await _harvest(tmp_path, caucuses=(HDC,))

        assert summary.caucuses["hdc"]["unreadable"]


class TestInternetArchive:
    def _capture(self, ts: str, digest: str, original: str = SRC_DOC) -> list[str]:
        return [ts, original, "200", "application/pdf", digest]

    async def test_a_capture_is_archived_from_its_original_bytes(self, tmp_path, sites) -> None:
        sites.cdx[SRC.host] = [self._capture("20261212000000", "AAAA")]
        snapshot = f"https://web.archive.org/web/20261212000000id_/{SRC_DOC}"
        sites.documents[snapshot] = NOVEMBER

        await _harvest(tmp_path, caucuses=(SRC,))

        store = _store(tmp_path, SRC)
        [rid] = store.latest()
        parsed = parse_coc_resource_id(rid)
        assert parsed.seen_on == date(2026, 12, 12)  # the capture's date, not today's
        assert parsed.document == "wp-content/uploads/2026/12/Final-List-Committee-on-Committee.pdf"
        [entry] = _manifest_entries(store)
        assert entry["url"] == snapshot
        assert entry[PROVENANCE_KEY] == PROVENANCE_INTERNET_ARCHIVE
        assert entry["original_url"] == SRC_DOC
        assert entry["ia_digest"] == "AAAA"

    async def test_the_blocked_sites_are_never_requested(self, tmp_path, sites) -> None:
        """Never past a block: SRC and HRC are read only through the Archive."""
        sites.cdx[SRC.host] = [self._capture("20261212000000", "AAAA")]
        sites.documents[f"https://web.archive.org/web/20261212000000id_/{SRC_DOC}"] = NOVEMBER

        await _harvest(tmp_path, caucuses=(SRC, HRC))

        assert sites.requested_hosts(sites.router) == {"web.archive.org"}

    async def test_a_known_capture_is_not_fetched_again(self, tmp_path, sites) -> None:
        sites.cdx[SRC.host] = [self._capture("20261212000000", "AAAA")]
        snapshot = f"https://web.archive.org/web/20261212000000id_/{SRC_DOC}"
        sites.documents[snapshot] = NOVEMBER
        await _harvest(tmp_path, caucuses=(SRC,))

        summary = await _harvest(tmp_path, caucuses=(SRC,), today=date(2026, 12, 13))

        fetched = [c for c in sites.router.calls if c.request.url.path.startswith("/web/")]
        assert len(fetched) == 1
        assert summary.caucuses["src"]["unchanged"] == 1

    async def test_a_second_capture_digest_is_a_revision(self, tmp_path, sites) -> None:
        sites.cdx[SRC.host] = [
            self._capture("20261212000000", "AAAA"),
            self._capture("20270106000000", "BBBB"),
        ]
        sites.documents[f"https://web.archive.org/web/20261212000000id_/{SRC_DOC}"] = NOVEMBER
        sites.documents[f"https://web.archive.org/web/20270106000000id_/{SRC_DOC}"] = JANUARY

        await _harvest(tmp_path, caucuses=(SRC,), today=date(2027, 1, 7))

        days = {parse_coc_resource_id(rid).seen_on for rid in _store(tmp_path, SRC).latest()}
        assert days == {date(2026, 12, 12), date(2027, 1, 6)}

    async def test_one_query_per_upload_month(self, tmp_path, sites) -> None:
        """The host-wide uploads prefix outran the Archive's 60 s gateway on HRC three times
        running on the first prod run (2026-12-01); one month's folder answered in 10–50 s.
        So the listing is asked one upload month of the cycle at a time."""
        await _harvest(tmp_path, caucuses=(HRC,))

        asked = [call.request.url.params["url"] for call in sites.cdx_route.calls]
        assert asked == [
            f"{HRC.host}/wp-content/uploads/2026/12/",
            f"{HRC.host}/wp-content/uploads/2026/11/",
        ]

    @pytest.mark.parametrize(
        ("today", "last"),
        [
            (date(2026, 11, 30), "2026/11"),
            (date(2026, 12, 31), "2026/12"),
            (date(2027, 1, 1), "2027/01"),
        ],
    )
    async def test_a_month_that_has_not_started_is_not_asked(
        self, tmp_path, sites, today, last
    ) -> None:
        """#708: WordPress files an upload by the day it was uploaded, so a folder of a month
        still to come holds nothing. In December, 26 of 101 CDX requests asked for 2027/01."""
        await _harvest(tmp_path, caucuses=(HRC,), today=today)

        asked = [call.request.url.params["url"] for call in sites.cdx_route.calls]
        assert asked[0] == f"{HRC.host}/wp-content/uploads/{last}/"
        assert asked[-1] == f"{HRC.host}/wp-content/uploads/2026/11/"

    async def test_captures_from_every_month_are_found(self, tmp_path, sites) -> None:
        january = SRC_DOC.replace("2026/12", "2027/01")
        sites.cdx[SRC.host] = [
            self._capture("20261212000000", "AAAA"),
            self._capture("20270106000000", "BBBB", january),
        ]
        sites.documents[f"https://web.archive.org/web/20261212000000id_/{SRC_DOC}"] = NOVEMBER
        sites.documents[f"https://web.archive.org/web/20270106000000id_/{january}"] = JANUARY

        summary = await _harvest(tmp_path, caucuses=(SRC,), today=date(2027, 1, 7))

        assert summary.caucuses["src"]["new_revisions"] == 2

    async def test_nothing_in_the_archive_yet_is_waiting(self, tmp_path, sites) -> None:
        summary = await _harvest(tmp_path, caucuses=(SRC, HRC))

        for code in ("src", "hrc"):
            assert summary.caucuses[code]["discovered"] == 0
            assert summary.caucuses[code]["unreadable"] is None
        assert not summary.degraded


class TestOperatorConditions:
    async def test_an_unreadable_index_degrades_but_the_others_still_run(
        self, tmp_path, sites
    ) -> None:
        sites.media_route.side_effect = lambda request: httpx.Response(500)
        post = (
            "Rep. A elected chair",
            f"{HDC.site}/blog/2026/12/10/a/",
            "Thu, 10 Dec 2026 18:00:00 +0000",
        )
        sites.feed_pages = [_rss(post, OLD_CLIP)]
        sites.documents[post[1]] = b"<html/>"

        summary = await _harvest(tmp_path, caucuses=CAUCUSES)

        assert "500" in summary.caucuses["sdc"]["unreadable"]
        assert summary.caucuses["hdc"]["new_revisions"] == 1
        assert summary.degraded

    async def test_a_malformed_index_entry_is_unreadable_not_a_crash(self, tmp_path, sites) -> None:
        """CR 1: one entry naming no document (a bare host) must not fail the run and skip
        the caucuses after it."""
        sites.media = [_media_entry(f"{SDC.site}/?", "2026-11-24T21:10:16")]
        sites.media[0]["title"]["rendered"] = "Committee list"
        post = (
            "Rep. A elected chair",
            f"{HDC.site}/blog/2026/12/10/a/",
            "Thu, 10 Dec 2026 18:00:00 +0000",
        )
        sites.feed_pages = [_rss(post, OLD_CLIP)]
        sites.documents[post[1]] = b"<html/>"

        summary = await _harvest(tmp_path, caucuses=(SDC, HDC))

        assert "names no document" in summary.caucuses["sdc"]["unreadable"]
        assert summary.caucuses["hdc"]["new_revisions"] == 1

    async def test_a_document_that_fails_to_fetch_is_unreadable(self, tmp_path, sites) -> None:
        sites.media = [_media_entry(SDC_2027)]
        sites.document_route.side_effect = lambda request: httpx.Response(503)

        summary = await _harvest(tmp_path, caucuses=(SDC,))

        assert summary.caucuses["sdc"]["unreadable"]
        assert summary.degraded

    async def test_every_failed_document_is_named(self, tmp_path, sites) -> None:
        """CR 8: the alert email names each failure, not only the last."""
        second = f"{UPLOADS}/2026/12/Committee-update.pdf"
        sites.media = [_media_entry(SDC_2027), _media_entry(second, "2026-12-01T00:00:00")]
        sites.document_route.side_effect = lambda request: httpx.Response(503)

        summary = await _harvest(tmp_path, caucuses=(SDC,))

        reason = summary.caucuses["sdc"]["unreadable"]
        assert "StandingCommitteeMembership2027" in reason
        assert "Committee-update" in reason

    async def test_discovery_finding_nothing_after_something_has_vanished(
        self, tmp_path, sites
    ) -> None:
        sites.media = [_media_entry(SDC_2027)]
        sites.documents[SDC_2027] = NOVEMBER
        await _harvest(tmp_path, caucuses=(SDC,))
        sites.media = []

        summary = await _harvest(tmp_path, caucuses=(SDC,), today=date(2026, 12, 2))

        assert summary.caucuses["sdc"]["vanished"] is True
        assert summary.degraded

    async def test_an_operator_file_alone_is_not_something_discovery_lost(
        self, tmp_path, sites
    ) -> None:
        """SRC's proposal handed over by hand, while the Archive still has nothing: waiting,
        not vanished."""
        path = tmp_path / "src.pdf"
        path.write_bytes(NOVEMBER)
        ingest_caucus_file(tmp_path / "raw", caucus=SRC, path=path, source_url=SRC_DOC, today=TODAY)

        summary = await _harvest(tmp_path / "raw", caucuses=(SRC,))

        assert summary.caucuses["src"]["vanished"] is False
        assert not summary.degraded

    async def test_past_day_one_the_cycle_is_closed(self, tmp_path, sites) -> None:
        summary = await _harvest(tmp_path, today=date(2027, 1, 12))

        assert summary.cycle_closed
        assert summary.degraded
        assert len(sites.router.calls) == 0

    async def test_day_one_itself_still_runs(self, tmp_path, sites) -> None:
        summary = await _harvest(tmp_path, today=date(2027, 1, 11))
        assert not summary.cycle_closed


def _row(day: date, src: dict[str, str], hrc: dict[str, str]) -> dict:
    """One finished run in the ledger: what it did with each Archive folder."""
    return {
        "today": day.isoformat(),
        "dry_run": False,
        "caucuses": {
            "src": {"unreadable": None, "folders": src},
            "hrc": {"unreadable": None, "folders": hrc},
        },
    }


#: Past November's two live weeks, so December is the one live folder.
LATE = date(2026, 12, 20)
NOVEMBER_READ = {"2026/11": READ}


def _last_read(days_ago: int, today: date = LATE) -> list[dict]:
    """A history whose last good read of both caucuses' December was ``days_ago`` days
    before ``today`` (and of November, yesterday: not due)."""
    return [
        _row(today - timedelta(days=1), NOVEMBER_READ, NOVEMBER_READ),
        _row(today - timedelta(days=days_ago), {"2026/12": READ}, {"2026/12": READ}),
    ]


class TestABusyArchive:
    """#708: once the Archive answers busy, it is asked nothing more that run. #816: each
    upload folder is read, kept and dated on its own, and only the age of a live folder's
    last good read is an alert."""

    def _busy(self, sites) -> None:
        sites.cdx_route.side_effect = lambda request: httpx.Response(503)

    def _busy_for(self, sites, *folders: str) -> None:
        """The Archive answers busy for these ``host/…/yyyy/mm/`` folders alone."""

        def answer(request: httpx.Request) -> httpx.Response:
            if any(folder in request.url.params["url"] for folder in folders):
                return httpx.Response(503)
            return sites._cdx(request)

        sites.cdx_route.side_effect = answer

    def _asked(self, sites, since: int = 0) -> list[str]:
        return [
            call.request.url.params["url"].replace("/wp-content/uploads/", " ").rstrip("/")
            for call in sites.cdx_route.calls[since:]
        ]

    async def test_it_is_asked_once_and_the_rest_are_not_asked(self, tmp_path, sites) -> None:
        self._busy(sites)

        summary = await _harvest(tmp_path, caucuses=(SRC, HRC), today=LATE, history=_last_read(1))

        [only] = self._asked(sites)
        asked, skipped = ("src", "hrc") if only.startswith(SRC.host) else ("hrc", "src")
        assert "2026/12: " in summary.caucuses[asked]["unreadable"]
        assert "503" in summary.caucuses[asked]["unreadable"]
        assert summary.caucuses[asked]["folders"] == {"2026/12": BUSY}
        # Not asked is not a failure: it only ages.
        assert summary.caucuses[skipped]["unreadable"] is None
        assert summary.caucuses[skipped]["folders"] == {"2026/12": NOT_ASKED}
        assert summary.caucuses[skipped]["days_unread"] == 1

    async def test_the_other_caucuses_still_run(self, tmp_path, sites) -> None:
        self._busy(sites)

        await _harvest(tmp_path, caucuses=CAUCUSES, history=[])

        assert sites.media_route.called
        assert sites.feed_route.called

    async def test_a_find_is_archived_though_another_folder_fails(self, tmp_path, sites) -> None:
        """The bug (#816): November's answer was thrown away when December's failed."""
        found = SRC_DOC.replace("2026/12", "2026/11")
        sites.cdx[SRC.host] = [["20261128000000", found, "200", "application/pdf", "AAAA"]]
        sites.documents[f"https://web.archive.org/web/20261128000000id_/{found}"] = NOVEMBER
        self._busy_for(sites, f"{SRC.host}/wp-content/uploads/2026/12/")
        history = [
            _row(date(2026, 12, 4), {"2026/12": READ, "2026/11": NOT_ASKED}, {}),
        ]

        summary = await _harvest(
            tmp_path, caucuses=(SRC,), today=date(2026, 12, 5), history=history
        )

        assert summary.caucuses["src"]["new_revisions"] == 1
        assert summary.caucuses["src"]["folders"] == {"2026/11": READ, "2026/12": BUSY}
        assert summary.caucuses["src"]["held"] == 1
        assert _store(tmp_path, SRC).latest()

    async def test_an_unread_folder_short_of_the_age_is_no_alert(self, tmp_path, sites) -> None:
        self._busy(sites)

        summary = await _harvest(
            tmp_path,
            caucuses=(SRC, HRC),
            today=LATE,
            history=_last_read(ALERT_AFTER_DAYS - 1),
        )

        for code in ("src", "hrc"):
            assert summary.caucuses[code]["days_unread"] == ALERT_AFTER_DAYS - 1
            assert summary.caucuses[code]["stale"] is False
        assert not summary.degraded

    async def test_five_days_without_a_good_read_is_an_alert(self, tmp_path, sites, caplog) -> None:
        """Asked and busy, or never asked: either way nobody has seen the folder since."""
        self._busy(sites)

        with caplog.at_level(logging.ERROR):
            summary = await _harvest(
                tmp_path, caucuses=(SRC, HRC), today=LATE, history=_last_read(ALERT_AFTER_DAYS)
            )

        for code in ("src", "hrc"):
            assert summary.caucuses[code]["stale"] is True
        assert summary.degraded
        # The email's headline is the first two fields of the first ERROR (#656).
        records = [r for r in caplog.records if r.message == "caucus_coc_archive_stale"]
        assert {r.caucus for r in records} == {"src", "hrc"}
        for record in records:
            assert record.levelno == logging.ERROR
            assert "Internet Archive" in record.unread and "2026-12-15" in record.unread
            assert "--from-file" in record.action
            assert len(record.unread) <= 60 and len(record.action) <= 60

    async def test_a_closed_folder_alerts_only_well_past_its_weekly_turn(
        self, tmp_path, sites
    ) -> None:
        self._busy_for(sites, "2026/11/")
        both = {"2026/12": READ, "2026/11": READ}

        async def on(day: date) -> dict:
            summary = await _harvest(
                tmp_path, caucuses=(SRC,), today=day, history=[_row(date(2026, 12, 15), both, both)]
            )
            assert summary.caucuses["src"]["folders"]["2026/12"] == READ
            assert summary.caucuses["src"]["folders"]["2026/11"] == BUSY
            assert summary.degraded is summary.caucuses["src"]["stale"]
            return summary.caucuses["src"]

        assert (await on(date(2026, 12, 26)))["alert_deferred"] is True
        assert (await on(date(2026, 12, 27)))["stale"] is True

    async def test_a_read_into_another_store_does_not_excuse_this_one(
        self, tmp_path, sites
    ) -> None:
        self._busy(sites)
        elsewhere = {**_last_read(1)[1], "root": str(tmp_path / "scratch")}
        ours = _last_read(ALERT_AFTER_DAYS)[1]

        summary = await _harvest(
            tmp_path / "raw", caucuses=(SRC, HRC), today=LATE, history=[elsewhere, ours]
        )

        assert summary.root == str(tmp_path / "raw")
        assert summary.caucuses["src"]["stale"] is True

    async def test_without_its_history_an_unread_folder_is_an_alert(self, tmp_path, sites) -> None:
        """No ledger, no age: fail toward the alert, never toward silence."""
        self._busy(sites)

        summary = await _harvest(tmp_path, caucuses=(SRC, HRC), today=LATE)

        for code in ("src", "hrc"):
            assert summary.caucuses[code]["days_unread"] is None
            assert summary.caucuses[code]["stale"] is True
        assert summary.degraded

    async def test_a_good_read_ends_it(self, tmp_path, sites) -> None:
        summary = await _harvest(
            tmp_path, caucuses=(SRC, HRC), today=LATE, history=_last_read(ALERT_AFTER_DAYS + 3)
        )

        assert summary.caucuses["src"]["days_unread"] == 0
        assert summary.caucuses["src"]["stale"] is False
        assert not summary.degraded

    @pytest.mark.parametrize(
        "answer",
        [httpx.Response(403), httpx.Response(200, text="<html>maintenance</html>")],
        ids=["a refusal", "a listing that is not JSON"],
    )
    async def test_a_lasting_answer_is_an_alert_at_once(self, tmp_path, sites, answer) -> None:
        sites.cdx_route.side_effect = lambda request: answer

        summary = await _harvest(tmp_path, caucuses=(SRC, HRC), today=LATE, history=_last_read(1))

        assert summary.caucuses["src"]["folders"] == {"2026/12": REFUSED}
        assert summary.caucuses["src"]["alert_deferred"] is False
        assert summary.degraded

    async def test_a_busy_snapshot_leaves_its_folder_unread(self, tmp_path, sites) -> None:
        """A find that could not be fetched: the folder must be asked again, not marked read."""
        sites.cdx[SRC.host] = [["20261212000000", SRC_DOC, "200", "application/pdf", "AAAA"]]
        sites.document_route.side_effect = lambda request: httpx.Response(503)

        summary = await _harvest(tmp_path, caucuses=(SRC,), today=LATE, history=_last_read(1))

        assert summary.caucuses["src"]["folders"] == {"2026/12": BUSY}
        assert summary.caucuses["src"]["alert_deferred"] is True
        assert not summary.degraded

    async def test_a_refused_snapshot_is_an_alert_at_once(self, tmp_path, sites) -> None:
        """A lasting answer on the document, not only on the listing, alerts (CR 2)."""
        sites.cdx[SRC.host] = [["20261212000000", SRC_DOC, "200", "application/pdf", "AAAA"]]
        sites.document_route.side_effect = lambda request: httpx.Response(403)

        summary = await _harvest(tmp_path, caucuses=(SRC,), today=LATE, history=_last_read(1))

        assert summary.caucuses["src"]["unreadable"]
        assert summary.caucuses["src"]["folders"] == {"2026/12": REFUSED}
        assert summary.degraded

    async def test_a_site_the_harvest_reads_itself_alerts_at_once(self, tmp_path, sites) -> None:
        """The age is for the Archive's weather alone: SDC and HDC are their own sites."""
        sites.media_route.side_effect = lambda request: httpx.Response(503)

        summary = await _harvest(tmp_path, caucuses=(SDC,), history=[])

        assert summary.caucuses["sdc"]["alert_deferred"] is False
        assert summary.degraded

    async def test_a_held_find_missing_from_a_folder_not_asked_has_not_vanished(
        self, tmp_path, sites
    ) -> None:
        """November holds the proposal and isn't due today: December's empty listing says
        nothing about it. Once November is read again and is empty, it has vanished."""
        found = SRC_DOC.replace("2026/12", "2026/11")
        sites.cdx[SRC.host] = [["20261128000000", found, "200", "application/pdf", "AAAA"]]
        sites.documents[f"https://web.archive.org/web/20261128000000id_/{found}"] = NOVEMBER
        await _harvest(tmp_path, caucuses=(SRC,), today=LATE, history=[])
        sites.cdx[SRC.host] = []

        quiet = await _harvest(tmp_path, caucuses=(SRC,), today=LATE, history=_last_read(1))
        gone = await _harvest(tmp_path, caucuses=(SRC,), today=LATE, history=[])

        assert quiet.caucuses["src"]["vanished"] is False
        assert gone.caucuses["src"]["vanished"] is True

    async def test_replaying_the_journal_no_caucus_is_starved(self, tmp_path, sites) -> None:
        """The Archive's recorded answers, 2026-12-10 to 12-28 (#816). ``1`` answered (in the
        end), ``0`` failed. A folder nobody asked about that day counts as failed, which is
        harsher than the Archive was, so the alert days here prove nothing and aren't
        checked. The old order left HRC unasked on 12-26, 12-27 and 12-28."""
        # (day, SRC 2026/11, SRC 2026/12, HRC 2026/11, HRC 2026/12)
        recorded = """
        10 1111|11 1011|12 1000|13 1111|14 1000|15 0011|16 1100|17 1111|18 1000|19 0000
        20 1111|21 0010|22 0000|23 1011|24 1110|25 1011|26 1000|27 1000|28 1000
        """.replace("\n", "|")
        history: list[dict] = [
            {"today": "2026-12-09", "dry_run": False, "caucuses": {"src": {"unreadable": None}}},
            {"today": "2026-12-07", "dry_run": False, "caucuses": {"hrc": {"unreadable": None}}},
        ]
        unasked = {"src": 0, "hrc": 0}
        requests = 0
        for cell in filter(str.strip, recorded.split("|")):
            day, answers = cell.split()
            down = [
                f"{host}/wp-content/uploads/2026/{month}/"
                for (host, month), good in zip(
                    [(SRC.host, 11), (SRC.host, 12), (HRC.host, 11), (HRC.host, 12)],
                    answers,
                    strict=True,
                )
                if good == "0"
            ]
            self._busy_for(sites, *down or ["nothing is down"])
            since = sites.cdx_route.call_count

            summary = await _harvest(
                tmp_path, caucuses=(SRC, HRC), today=date(2026, 12, int(day)), history=history
            )

            requests += len(self._asked(sites, since))
            for code in unasked:
                states = set(summary.caucuses[code]["folders"].values())
                unasked[code] = unasked[code] + 1 if states <= {NOT_ASKED} else 0
                assert unasked[code] <= 1, f"{code} unasked two runs in a row on 12-{day}"
            history.insert(
                0, {"today": summary.today, "dry_run": False, "caucuses": summary.caucuses}
            )
        assert requests <= 54  # the queries the old order sent on these days


class TestOperatorFile:
    """The operator-supplied path, end to end (#647 acceptance)."""

    def _ingest(self, root, tmp_path, **kwargs):
        kwargs.setdefault("today", TODAY)
        return ingest_caucus_file(
            root, caucus=SRC, path=self._file(tmp_path), source_url=SRC_DOC, **kwargs
        )

    def _file(self, tmp_path, body: bytes = NOVEMBER) -> Path:
        path = tmp_path / "handed-over" / "proposal.pdf"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(body)
        return path

    def test_it_lands_under_the_id_a_fetch_would_use(self, tmp_path) -> None:
        root = tmp_path / "raw"
        result = ingest_caucus_file(
            root, caucus=SRC, path=self._file(tmp_path), source_url=SRC_DOC, today=TODAY
        )

        store = _store(root, SRC)
        [rid] = store.latest()
        assert rid == result.resource_id
        parsed = parse_coc_resource_id(rid)
        assert parsed.document == "wp-content/uploads/2026/12/Final-List-Committee-on-Committee.pdf"
        assert parsed.seen_on == TODAY
        [entry] = _manifest_entries(store)
        assert entry[PROVENANCE_KEY] == PROVENANCE_OPERATOR_SUPPLIED
        assert entry["url"] == SRC_DOC
        assert entry["sha256"] == hashlib.sha256(NOVEMBER).hexdigest()
        assert entry["content_type"] == "application/pdf"

    def test_a_stated_seen_on_date_is_kept(self, tmp_path) -> None:
        result = ingest_caucus_file(
            tmp_path / "raw",
            caucus=SRC,
            path=self._file(tmp_path),
            source_url=SRC_DOC,
            seen_on=date(2026, 11, 28),
            today=TODAY,
        )
        assert parse_coc_resource_id(result.resource_id).seen_on == date(2026, 11, 28)

    def test_a_future_seen_on_date_is_refused(self, tmp_path) -> None:
        """CR 3: a revision can't be first seen after the day it is archived."""
        with pytest.raises(ValueError, match="seen_on"):
            self._ingest(tmp_path / "raw", tmp_path, seen_on=date(2026, 12, 2))
        assert not (tmp_path / "raw").exists()

    def test_the_same_bytes_twice_write_once(self, tmp_path) -> None:
        root = tmp_path / "raw"
        self._ingest(root, tmp_path)
        again = self._ingest(root, tmp_path, today=date(2026, 12, 5))
        assert again.unchanged
        assert len(_store(root, SRC).manifest_paths()) == 1

    async def test_the_archive_later_finding_the_same_bytes_adds_nothing(
        self, tmp_path, sites
    ) -> None:
        root = tmp_path / "raw"
        self._ingest(root, tmp_path)
        sites.cdx[SRC.host] = [["20261212000000", SRC_DOC, "200", "application/pdf", "AAAA"]]
        sites.documents[f"https://web.archive.org/web/20261212000000id_/{SRC_DOC}"] = NOVEMBER

        summary = await _harvest(root, caucuses=(SRC,), today=date(2026, 12, 13))

        assert summary.caucuses["src"]["unchanged"] == 1
        assert len(_store(root, SRC).latest()) == 1

    def test_an_archive_url_can_be_stated(self, tmp_path) -> None:
        stated = f"https://web.archive.org/web/20261212000000/{SRC_DOC}"
        result = ingest_caucus_file(
            tmp_path / "raw", caucus=SRC, path=self._file(tmp_path), source_url=stated, today=TODAY
        )
        assert parse_coc_resource_id(result.resource_id).document.endswith("Committee.pdf")

    @pytest.mark.parametrize(
        "stated",
        [
            f"{HRC.site}/wp-content/uploads/2026/12/HRC-committees.pdf",
            f"https://web.archive.org/web/20261212000000id_/{HRC.site}/wp-content/x.pdf",
            "https://src.wastateleg.org.evil.example/wp-content/x.pdf",
        ],
    )
    def test_a_url_on_another_caucus_site_is_refused(self, tmp_path, stated) -> None:
        with pytest.raises(ValueError, match="src.wastateleg.org"):
            ingest_caucus_file(
                tmp_path / "raw",
                caucus=SRC,
                path=self._file(tmp_path),
                source_url=stated,
                today=TODAY,
            )
        assert not (tmp_path / "raw").exists()

    def test_a_dry_run_validates_and_writes_nothing(self, tmp_path) -> None:
        result = ingest_caucus_file(
            tmp_path / "raw",
            caucus=SRC,
            path=self._file(tmp_path),
            source_url=SRC_DOC,
            today=TODAY,
            dry_run=True,
        )
        assert result.resource_id.startswith("coc:2027-28:")
        assert not (tmp_path / "raw").exists()

    def test_through_the_cli_with_the_integrity_sweep_green(self, tmp_path, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: TODAY)
        root = tmp_path / "raw"
        path = self._file(tmp_path)
        digest = hashlib.sha256(NOVEMBER).hexdigest()

        code = raw_harvest_module.main(
            [
                "--root",
                str(root),
                "--caucus",
                "src",
                "--from-file",
                str(path),
                "--source-url",
                SRC_DOC,
                "--sha256",
                digest,
                "--seen-on",
                "2026-11-28",
                "--json",
            ]
        )

        assert code == EXIT_OK
        [rid] = _store(root, SRC).latest()
        assert parse_coc_resource_id(rid).seen_on == date(2026, 11, 28)
        assert raw_integrity.main(["--root", str(root), "--expect-objects", "--json"]) == EXIT_OK

    def test_the_cli_refuses_a_digest_mismatch(self, tmp_path, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        code = raw_harvest_module.main(
            [
                "--root",
                str(tmp_path / "raw"),
                "--caucus",
                "src",
                "--from-file",
                str(self._file(tmp_path)),
                "--source-url",
                SRC_DOC,
                "--sha256",
                "0" * 64,
            ]
        )
        assert code == EXIT_CONFIG
        assert not (tmp_path / "raw").exists()

    @pytest.mark.parametrize(
        "argv",
        [
            ["--from-file", "x.pdf", "--caucus", "src"],
            ["--from-file", "x.pdf", "--source-url", SRC_DOC],
            ["--from-file", "x.pdf", "--source-url", SRC_DOC, "--caucus", "src", "--caucus", "hrc"],
            ["--source-url", SRC_DOC],
            ["--seen-on", "2026-12-12"],
        ],
    )
    def test_the_cli_refuses_an_incomplete_handover(self, tmp_path, monkeypatch, argv) -> None:
        patch_job_runtime(monkeypatch)
        assert raw_harvest_module.main(["--root", str(tmp_path), *argv]) == EXIT_CONFIG


class TestCli:
    def test_slug_is_stable(self) -> None:
        assert JOB_SLUG == "caucus-coc-raw-harvest"

    def test_a_new_revision_exits_zero(self, tmp_path, sites, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: TODAY)
        sites.media = [_media_entry(SDC_2027)]
        sites.documents[SDC_2027] = NOVEMBER
        assert raw_harvest_module.main(["--root", str(tmp_path), "--json"]) == EXIT_OK

    def test_an_operator_condition_exits_four(self, tmp_path, sites, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: TODAY)
        sites.cdx_route.side_effect = lambda request: httpx.Response(503)
        assert raw_harvest_module.main(["--root", str(tmp_path)]) == EXIT_DEGRADED

    def test_a_busy_archive_reads_its_history_from_the_ledger(
        self, tmp_path, sites, monkeypatch
    ) -> None:
        """The job's own finished runs say when each folder was last read (#816)."""
        patch_job_runtime(monkeypatch)
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: LATE)
        sites.cdx_route.side_effect = lambda request: httpx.Response(503)
        asked: list[tuple[str, int]] = []

        async def recent_counters(session, job_slug, *, limit):
            asked.append((job_slug, limit))
            return history

        monkeypatch.setattr(raw_harvest_module, "recent_counters", recent_counters)
        history = _last_read(ALERT_AFTER_DAYS - 1)
        assert raw_harvest_module.main(["--root", str(tmp_path)]) == EXIT_OK
        history = _last_read(ALERT_AFTER_DAYS)
        assert raw_harvest_module.main(["--root", str(tmp_path)]) == EXIT_DEGRADED
        assert asked[0][0] == JOB_SLUG

    def test_a_ledger_that_cannot_be_read_means_an_alert(
        self, tmp_path, sites, monkeypatch, capfd
    ) -> None:
        patch_job_runtime(monkeypatch)
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: TODAY)
        sites.cdx_route.side_effect = lambda request: httpx.Response(503)

        async def broken(session, job_slug, *, limit):
            raise RuntimeError("the database is down")

        monkeypatch.setattr(raw_harvest_module, "recent_counters", broken)
        assert raw_harvest_module.main(["--root", str(tmp_path)]) == EXIT_DEGRADED
        # run_job configures logging itself, so the record is read where it lands.
        assert '"message": "caucus_coc_history_unknown"' in capfd.readouterr().out

    def test_a_ledger_switched_off_means_an_alert(self, tmp_path, sites, monkeypatch) -> None:
        """With the ledger off, its rows are stale: they can't excuse today."""
        patch_job_runtime(monkeypatch)
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: TODAY)
        monkeypatch.setenv("USA_WA_JOB_LEDGER", "0")
        sites.cdx_route.side_effect = lambda request: httpx.Response(503)

        async def quiet(session, job_slug, *, limit):
            return []

        monkeypatch.setattr(raw_harvest_module, "recent_counters", quiet)
        assert raw_harvest_module.main(["--root", str(tmp_path)]) == EXIT_DEGRADED

    def test_a_closed_cycle_exits_four(self, tmp_path, sites, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: date(2027, 1, 12))
        assert raw_harvest_module.main(["--root", str(tmp_path)]) == EXIT_DEGRADED

    def test_one_caucus_can_be_asked_for(self, tmp_path, sites, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: TODAY)
        assert raw_harvest_module.main(["--root", str(tmp_path), "--caucus", "hdc"]) == EXIT_OK
        assert sites.requested_hosts(sites.router) == {HDC.host}

    def test_the_root_defaults_to_the_env(self, tmp_path, sites, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: TODAY)
        monkeypatch.setenv(RAW_ROOT_ENV, str(tmp_path))
        sites.media = [_media_entry(SDC_2027)]
        sites.documents[SDC_2027] = NOVEMBER
        assert raw_harvest_module.main(["--caucus", "sdc"]) == EXIT_OK
        assert _store(tmp_path).latest()


SLATE_DAY = date(2026, 12, 8)
MID_SHA = hashlib.sha256(MESSAGE_ID.strip("<>").encode()).hexdigest()
EMAIL_ARGS = ["--from-email", "x.eml", "--arc-key-file", "k.txt", "--caucus", "hdc"]


class TestOperatorEmail:
    """A caucus slate handed over as an email, checked by its ARC chain (#704)."""

    def _paths(self, tmp_path, message: bytes | None = None) -> tuple[Path, Path]:
        folder = tmp_path / "handed-over"
        folder.mkdir(exist_ok=True)
        eml = folder / "slate.eml"
        eml.write_bytes(message if message is not None else slate_email())
        key = folder / "arc.txt"
        key.write_bytes(arc_key_txt() + b"\n")
        return eml, key

    def _ingest(self, root, tmp_path, message=None, caucus=HDC, **kwargs):
        eml, key = self._paths(tmp_path, message)
        kwargs.setdefault("today", SLATE_DAY)
        return ingest_caucus_email(root, caucus=caucus, path=eml, arc_key_path=key, **kwargs)

    def test_it_lands_as_a_dated_revision_named_by_its_message(self, tmp_path) -> None:
        root = tmp_path / "raw"
        result = self._ingest(root, tmp_path)

        parsed = parse_coc_resource_id(result.resource_id)
        assert parsed.biennium == "2027-28"
        assert parsed.document == f"email/{MID_SHA[:16]}"
        [entry] = _manifest_entries(_store(root, HDC))
        assert entry[PROVENANCE_KEY] == PROVENANCE_OPERATOR_SUPPLIED
        assert entry["url"] == f"urn:usa-wa:message-id-sha256:{MID_SHA}"
        assert entry["content_type"] == "message/rfc822"

    def test_the_manifest_records_a_proposal_and_its_signed_facts(self, tmp_path) -> None:
        root = tmp_path / "raw"
        self._ingest(root, tmp_path)
        [entry] = _manifest_entries(_store(root, HDC))
        assert entry["stage"] == "proposed"
        assert entry["email_subject"] == SUBJECT
        assert entry["email_date"] == "2026-12-07T20:41:44.000000Z"
        assert entry["email_from_domain"] == "updates.leg.wa.gov"
        assert entry["message_id_sha256"] == MID_SHA
        assert entry["dkim_domain"] == "updates.leg.wa.gov"
        assert entry["dkim_selector"] == "leg-test"
        assert entry["verified_by"] == "arc"
        assert entry["arc_sealer"] == "google.com"
        assert entry["arc_key"] == "arc-test._domainkey.google.com"
        assert entry["arc_key_sha256"] == hashlib.sha256(arc_key_txt()).hexdigest()
        assert entry["arc_instances"] == 2
        assert entry["govdelivery_accounts"] == ["WALEGHDCMEDIA"]

    def test_no_address_or_message_id_reaches_the_manifest_or_the_log(
        self, tmp_path, caplog
    ) -> None:
        caplog.set_level(logging.DEBUG)
        root = tmp_path / "raw"
        self._ingest(root, tmp_path)
        [manifest] = _store(root, HDC).manifest_paths()
        published = manifest.read_text() + caplog.text
        for secret in (RECIPIENT, LIST_ADDRESS, MESSAGE_ID.strip("<>"), "handed-over"):
            assert secret not in published

    def test_the_stored_bytes_carry_no_individual_recipient(self, tmp_path) -> None:
        root = tmp_path / "raw"
        result = self._ingest(root, tmp_path)
        stored = _store(root, HDC).object_path(result.sha256).read_bytes()
        assert RECIPIENT.encode() not in stored
        assert b"Delivered-To" not in stored

    def test_seen_on_defaults_to_the_day_it_was_sent(self, tmp_path) -> None:
        result = self._ingest(tmp_path / "raw", tmp_path)
        assert parse_coc_resource_id(result.resource_id).seen_on == date(2026, 12, 7)

    def test_a_stated_seen_on_is_kept_and_a_future_one_refused(self, tmp_path) -> None:
        kept = self._ingest(tmp_path / "a", tmp_path, seen_on=date(2026, 12, 8))
        assert parse_coc_resource_id(kept.resource_id).seen_on == date(2026, 12, 8)
        with pytest.raises(ValueError, match="seen_on"):
            self._ingest(tmp_path / "b", tmp_path, seen_on=date(2026, 12, 9))
        assert not (tmp_path / "b").exists()

    def test_a_second_export_of_the_message_writes_nothing(self, tmp_path) -> None:
        """Trace headers differ between exports; the archived bytes don't."""
        root = tmp_path / "raw"
        # One message: each seal stamps its time (t=), so a fresh build is another message.
        message = slate_email()
        self._ingest(root, tmp_path, message=message)
        again = self._ingest(root, tmp_path, message=with_trace(message))
        assert again.unchanged
        assert len(_store(root, HDC).manifest_paths()) == 1

    def test_an_unverified_message_is_refused_and_nothing_written(self, tmp_path) -> None:
        with pytest.raises(ValueError, match="ARC"):
            self._ingest(tmp_path / "raw", tmp_path, message=govdelivery_message())
        assert not (tmp_path / "raw").exists()

    def test_a_message_of_another_caucus_is_refused(self, tmp_path) -> None:
        with pytest.raises(ValueError, match=SDC.host):
            self._ingest(tmp_path / "raw", tmp_path, caucus=SDC)
        assert not (tmp_path / "raw").exists()

    def test_a_message_linking_two_caucuses_is_refused(self, tmp_path) -> None:
        both = BODY_HTML + f'<a href="{HRC.site}/news/">HRC</a>'
        message = slate_email(message=govdelivery_message(body_html=both))
        with pytest.raises(ValueError, match=HRC.host):
            self._ingest(tmp_path / "raw", tmp_path, message=message)

    def test_a_dry_run_verifies_and_writes_nothing(self, tmp_path) -> None:
        result = self._ingest(tmp_path / "raw", tmp_path, dry_run=True)
        assert result.resource_id.startswith("coc:2027-28:2026-12-07:")
        assert not (tmp_path / "raw").exists()

    async def test_the_next_recheck_holds_it_and_never_calls_it_vanished(
        self, tmp_path, sites
    ) -> None:
        """Discovery never finds an email, and an operator's revision is no baseline."""
        root = tmp_path / "raw"
        self._ingest(root, tmp_path)

        summary = await _harvest(root, caucuses=(HDC,), today=SLATE_DAY)

        assert summary.caucuses["hdc"]["held"] == 1
        assert summary.caucuses["hdc"]["vanished"] is False
        assert not summary.degraded

    def test_through_the_cli_with_the_integrity_sweep_green(self, tmp_path, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: SLATE_DAY)
        root = tmp_path / "raw"
        eml, key = self._paths(tmp_path)
        argv = ["--root", str(root), "--caucus", "hdc", "--from-email", str(eml)]
        argv += ["--arc-key-file", str(key), "--seen-on", "2026-12-07", "--json"]

        assert raw_harvest_module.main(argv) == EXIT_OK
        [rid] = _store(root, HDC).latest()
        assert parse_coc_resource_id(rid).seen_on == date(2026, 12, 7)
        assert raw_integrity.main(["--root", str(root), "--expect-objects", "--json"]) == EXIT_OK

    def test_the_cli_refuses_a_forged_message_with_exit_two(self, tmp_path, monkeypatch) -> None:
        patch_job_runtime(monkeypatch)
        monkeypatch.setattr(raw_harvest_module, "_today", lambda: SLATE_DAY)
        eml, key = self._paths(tmp_path, slate_email().replace(b"Cortes", b"Someone"))
        argv = ["--root", str(tmp_path / "raw"), "--caucus", "hdc", "--from-email", str(eml)]
        assert raw_harvest_module.main([*argv, "--arc-key-file", str(key)]) == EXIT_CONFIG
        assert not (tmp_path / "raw").exists()

    @pytest.mark.parametrize(
        "argv",
        [
            ["--from-email", "x.eml", "--caucus", "hdc"],
            ["--from-email", "x.eml", "--arc-key-file", "k.txt"],
            ["--arc-key-file", "k.txt", "--caucus", "hdc"],
            [*EMAIL_ARGS, "--caucus", "sdc"],
            [*EMAIL_ARGS, "--from-file", "y"],
            [*EMAIL_ARGS, "--source-url", SRC_DOC],
            [*EMAIL_ARGS, "--sha256", "ab"],
        ],
    )
    def test_the_cli_refuses_an_incomplete_email_handover(self, tmp_path, monkeypatch, argv):
        patch_job_runtime(monkeypatch)
        assert raw_harvest_module.main(["--root", str(tmp_path), *argv]) == EXIT_CONFIG
