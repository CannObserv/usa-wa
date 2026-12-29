"""The section-text harvest (#762): title listings → chapter listings → pages → ``text/``."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from bill_text_fakes import entries
from section_text_fakes import WRITTEN, FakeRcw, FakeWac, page

from clearinghouse_core.job import EXIT_DEGRADED, JobContext
from clearinghouse_core.rawstore import RawStore
from clearinghouse_core.textstore import TextStore
from usa_wa_adapter_legislature.committee_actions.raw_backfill import exclusive_lock
from usa_wa_adapter_legislature.ocrfiles import raw_harvest as index_module
from usa_wa_adapter_legislature.ocrfiles import transport as transport_module
from usa_wa_adapter_legislature.ocrfiles.coverage import CODE, STATUTE
from usa_wa_adapter_legislature.ocrfiles.raw_harvest import lock_path
from usa_wa_adapter_legislature.ocrfiles.snapshot import CodeState
from usa_wa_adapter_legislature.section_text import harvest as harvest_module
from usa_wa_adapter_legislature.section_text.harvest import DAILY_CAP, TEXT_CODES, harvest_sections
from usa_wa_adapter_legislature.text_capture import LOCK_WAIT, MAX_FAILURES_IN_A_ROW

HOST = "lawfilesext.leg.wa.gov"
#: The refresh that held the index, and the harvest's own start the next evening.
INDEXED = datetime(2026, 12, 29, 8, 3, tzinfo=UTC)
NOW = datetime(2026, 12, 30, 2, 0, tzinfo=UTC)
DAY = timedelta(days=1)


@pytest.fixture
def wac():
    fake = FakeWac(now=NOW)
    fake.write("314-55-005")
    fake.write("314-55-010")
    fake.write("314-01-005")
    with respx.mock(assert_all_called=False) as router:
        router.route(host=HOST).mock(side_effect=fake.handler)
        yield fake


@pytest.fixture
def roots(tmp_path):
    return tmp_path / "raw", tmp_path / "text"


@pytest.fixture
def no_backoff(monkeypatch):
    monkeypatch.setattr(transport_module, "_backoff", [(0.0, 0.0)])


async def _run(roots, wac, *, now=NOW, **over):
    """One run over the WAC alone, unless ``codes`` says else."""
    wac.now = now
    wac.forget()
    return await harvest_sections(*roots, now=lambda: now, **{"codes": (CODE,), **over})


async def _baseline(roots, wac) -> None:
    wac.hold_index(roots[0], at=INDEXED)
    summary = await _run(roots, wac)
    assert (summary.complete, summary.degraded) == (True, False)


def _text(roots) -> TextStore:
    return TextStore(roots[1], CODE.slug)


def _raw(roots) -> RawStore:
    return RawStore(roots[0], CODE.slug)


# -- the first copy --------------------------------------------------------------------------


async def test_every_section_is_kept_as_served_with_the_listing_that_led_to_it(roots, wac) -> None:
    body = page("314-55-005", "Cannabis \x93rules\x94.").replace(b"\xc2", b"")
    wac.write("314-55-005", body)
    wac.hold_index(roots[0], at=INDEXED)
    summary = await _run(roots, wac)
    assert not summary.degraded
    assert summary.complete
    assert summary.requests == 5
    counts = summary.codes["wac"]
    assert (counts.chapters, counts.listings, counts.sections) == (2, {"new": 2}, 3)
    assert (counts.new, counts.captured, counts.outstanding) == (3, 3, 0)

    store = _text(roots)
    entry = {e["resource_id"]: e for e in entries(store)}["wac-section:314-55-005"]
    assert store.read_object(entry["sha256"]) == body
    assert entry["listed_modified"] == "2024-07-12T08:18:00"
    assert entry["last_modified"] == "Fri, 12 Jul 2024 15:18:40 GMT"
    assert entry["list_fetched_at"] == "2026-12-30T02:00:00.000000Z"
    assert entry["listed_document"] == {
        "cite": "314-55-005",
        "chapter": "314-55",
        "name": "WAC  314 - 55 -005.htm",
        "size": len(body),
    }
    assert (entry["requests"], entry["provenance"]) == (1, "fetched")


async def test_a_chapters_listing_is_kept_in_the_raw_store(roots, wac) -> None:
    await _baseline(roots, wac)
    held = {e["resource_id"]: e for e in entries(_raw(roots))}["wac-chapter:314-55"]
    assert held["status"] == "ok"
    assert held["mode"] == "section-text"
    assert held["listed_modified"] == "2024-07-12T08:18:00"
    assert held["list_fetched_at"] == "2026-12-29T08:03:00.000000Z"
    assert (held["requests"], held["provenance"]) == (1, "fetched")
    assert b"-005.htm" in _raw(roots).read_object(held["sha256"])


async def test_a_second_night_asks_for_nothing(roots, wac) -> None:
    await _baseline(roots, wac)
    kept = len(_text(roots).manifest_paths()), len(_raw(roots).manifest_paths())
    summary = await _run(roots, wac, now=NOW + DAY)
    assert (summary.requests, summary.complete) == (0, True)
    assert (len(_text(roots).manifest_paths()), len(_raw(roots).manifest_paths())) == kept


async def test_a_chapter_that_left_the_code_is_not_asked_for(roots, wac) -> None:
    wac.leftovers = {"314-01"}
    wac.hold_index(roots[0], at=INDEXED)
    assert (await _run(roots, wac)).complete
    assert wac.asked() == ["314-55", "314-55-005", "314-55-010"]


async def test_with_no_index_held_nothing_is_asked(roots, wac) -> None:
    summary = await _run(roots, wac)
    assert (summary.requests, summary.degraded, summary.complete) == (0, True, False)
    assert not summary.codes["wac"].index_held


# -- a publication ---------------------------------------------------------------------------


async def test_a_changed_section_is_asked_for_by_date_and_kept_beside_the_old(roots, wac) -> None:
    await _baseline(roots, wac)
    wac.write("314-55-010", page("314-55-010", "Amended."), at=NOW + DAY)
    wac.hold_index(roots[0], at=INDEXED + 2 * DAY)
    summary = await _run(roots, wac, now=NOW + 2 * DAY)
    assert wac.asked() == ["314-55", "314-55-010"]
    assert wac.requests[1].headers["if-modified-since"] == "Fri, 12 Jul 2024 15:18:40 GMT"
    assert (summary.codes["wac"].changed, summary.codes["wac"].listings) == (1, {"moved": 1})
    versions = [e for e in entries(_text(roots)) if e["resource_id"] == "wac-section:314-55-010"]
    assert len({e["sha256"] for e in versions}) == 2


async def test_a_publication_lists_the_moved_chapters_first_then_every_other(roots, wac) -> None:
    await _baseline(roots, wac)
    wac.write("314-01-005", page("314-01-005", "Amended."), at=NOW + DAY)
    wac.hold_index(roots[0], at=INDEXED + 2 * DAY, currency="January 6, 2027")
    summary = await _run(roots, wac, now=NOW + 2 * DAY)
    assert wac.asked() == ["314-01", "314-01-005", "314-55"]
    assert summary.codes["wac"].listings == {"moved": 1, "sweep": 1}
    assert summary.codes["wac"].changed_unmoved == []
    assert (await _run(roots, wac, now=NOW + 3 * DAY)).requests == 0


async def test_the_sweep_finds_a_change_the_directorys_date_missed(roots, wac) -> None:
    """The measurement that would prove the dates, or show they can't be relied on."""
    await _baseline(roots, wac)
    wac.write("314-55-010", page("314-55-010", "Amended."), at=NOW + DAY)
    wac.dated["314-55"] = WRITTEN
    wac.hold_index(roots[0], at=INDEXED + 2 * DAY, currency="January 6, 2027")
    summary = await _run(roots, wac, now=NOW + 2 * DAY)
    assert summary.codes["wac"].changed == 1
    assert summary.codes["wac"].changed_unmoved == ["314-55"]
    assert not summary.degraded


async def test_the_clocks_changing_moves_nothing(roots, wac) -> None:
    await _baseline(roots, wac)
    wac.hold_index(roots[0], at=datetime(2027, 3, 16, 8, tzinfo=UTC), currency="March 3, 2027")
    summary = await _run(roots, wac, now=datetime(2027, 3, 17, 2, tzinfo=UTC))
    assert summary.codes["wac"].listings == {"sweep": 2}
    assert summary.requests == 2
    assert summary.codes["wac"].changed_unmoved == []


async def test_a_repealed_section_is_no_longer_asked_for_and_its_copies_stay(roots, wac) -> None:
    await _baseline(roots, wac)
    wac.drop("314-55-010")
    wac.dated["314-55"] = NOW + DAY
    wac.hold_index(roots[0], at=INDEXED + 2 * DAY)
    summary = await _run(roots, wac, now=NOW + 2 * DAY)
    assert wac.requests and summary.complete
    assert (summary.requests, summary.codes["wac"].sections) == (1, 2)
    assert "wac-section:314-55-010" in _text(roots).latest()


async def test_a_file_put_back_with_an_older_date_is_asked_for_whole(roots, wac) -> None:
    await _baseline(roots, wac)
    wac.write("314-55-010", page("314-55-010", "Restored."), at=WRITTEN - 30 * DAY)
    wac.dated["314-55"] = NOW + DAY
    wac.hold_index(roots[0], at=INDEXED + 2 * DAY)
    summary = await _run(roots, wac, now=NOW + 2 * DAY)
    assert (summary.codes["wac"].changed, summary.codes["wac"].not_modified) == (1, 0)
    assert "if-modified-since" not in wac.requests[1].headers


async def test_moved_chapters_come_before_the_rest_of_the_first_copy(roots, wac) -> None:
    wac.write("98-08-010")
    wac.hold_index(roots[0], at=INDEXED)
    await _run(roots, wac, max_requests=3)  # all of 314-55, and nothing else
    wac.write("314-55-005", page("314-55-005", "Amended."), at=NOW + DAY)
    wac.hold_index(roots[0], at=INDEXED + 2 * DAY)
    await _run(roots, wac, now=NOW + 2 * DAY)
    assert wac.asked() == ["314-55", "314-55-005", "314-01", "314-01-005", "98-08", "98-08-010"]


# -- both codes ------------------------------------------------------------------------------


@pytest.fixture
def rcw(wac):
    """The RCW on the same server, its requests in the WAC's own list."""
    fake = FakeRcw(now=NOW, requests=wac.requests)
    fake.write("51.36.010")
    fake.write("51.36.015")
    wac.beside = fake
    return fake


def _both(wac, rcw) -> list[str]:
    """Every request in order, each read by the code it went to."""
    return [w if w[0] != "/" else r for w, r in zip(wac.asked(), rcw.asked(), strict=True)]


def _hold(roots, *codes, at, **over) -> None:
    for fake in codes:
        fake.hold_index(roots[0], at=at, **over)


async def test_the_rcws_first_copy_follows_the_wacs(roots, wac, rcw) -> None:
    _hold(roots, rcw, wac, at=INDEXED)
    summary = await _run(roots, wac, codes=TEXT_CODES)
    assert _both(wac, rcw) == [
        *("314-55", "314-55-005", "314-55-010", "314-01", "314-01-005"),
        *("51.36", "51.36.010", "51.36.015"),
    ]
    assert (summary.complete, summary.degraded) == (True, False)
    assert {c: n.captured for c, n in summary.codes.items()} == {"wac": 3, "rcw": 2}
    held = TextStore(roots[1], STATUTE.slug)
    assert set(held.latest()) == {"rcw-section:51.36.010", "rcw-section:51.36.015"}
    assert "rcw-chapter:51.36" in RawStore(roots[0], STATUTE.slug).latest()


async def test_a_moved_chapter_of_either_code_comes_before_a_first_copy(roots, wac, rcw) -> None:
    rcw.write("9A.04.010")
    _hold(roots, rcw, wac, at=INDEXED)
    await _run(roots, wac, codes=TEXT_CODES, max_requests=8)  # all but RCW 9A.04
    at = NOW + DAY
    rcw.write("51.36.010", page("51.36.010", "Amended."), at=at)
    wac.write("314-01-005", page("314-01-005", "Amended."), at=at)
    _hold(roots, rcw, wac, at=INDEXED + 2 * DAY)
    await _run(roots, wac, now=NOW + 2 * DAY, codes=TEXT_CODES)
    assert _both(wac, rcw) == [
        *("314-01", "314-01-005", "51.36", "51.36.010"),
        *("9A.04", "9A.04.010"),
    ]


async def test_the_wacs_sweep_comes_before_the_rcws_first_copy(roots, wac, rcw) -> None:
    """The WAC's changes are overwritten in two weeks; the RCW's first copy may take one."""
    _hold(roots, wac, at=INDEXED)
    await _run(roots, wac)
    _hold(roots, wac, at=INDEXED + 2 * DAY, currency="January 6, 2027")
    _hold(roots, rcw, at=INDEXED + 2 * DAY)
    summary = await _run(roots, wac, now=NOW + 2 * DAY, codes=TEXT_CODES)
    assert _both(wac, rcw) == ["314-55", "314-01", "51.36", "51.36.010", "51.36.015"]
    assert summary.codes["wac"].listings == {"sweep": 2}


@pytest.mark.parametrize("troubled", ["wac", "rcw"])
async def test_one_codes_trouble_does_not_stop_the_other(roots, wac, rcw, troubled) -> None:
    fakes = {"wac": wac, "rcw": rcw}
    bad = fakes[troubled]
    for n in range(10, 20):
        bad.write(f"98{bad.sep}{n}{bad.sep}010")
    bad.broken = dict.fromkeys(bad.chapters, 500)
    _hold(roots, rcw, wac, at=INDEXED)
    summary = await _run(roots, wac, codes=TEXT_CODES)
    [other] = {"wac", "rcw"} - {troubled}
    assert summary.codes[troubled].listing_errors == MAX_FAILURES_IN_A_ROW
    assert "fetches in a row failed" in summary.codes[troubled].stopped
    assert (summary.codes[other].complete, summary.codes[other].stopped) == (True, None)
    assert (summary.paused, summary.degraded, summary.complete) == (None, True, False)


async def test_the_days_cap_is_one_for_both_codes(roots, wac, rcw) -> None:
    _hold(roots, rcw, wac, at=INDEXED)
    first = await _run(roots, wac, codes=TEXT_CODES, daily_cap=6)
    assert first.paused == "the 6-request daily cap is spent"
    assert (first.codes["wac"].complete, first.codes["rcw"].complete) == (True, False)
    assert not first.complete
    again = await _run(roots, wac, now=NOW + timedelta(hours=1), codes=TEXT_CODES, daily_cap=6)
    assert (again.daily_used, again.requests) == (6, 0)


async def test_a_code_with_no_index_is_said_and_the_other_goes_on(roots, wac, rcw) -> None:
    _hold(roots, wac, at=INDEXED)
    summary = await _run(roots, wac, codes=TEXT_CODES)
    assert (summary.degraded, summary.complete) == (True, False)
    assert (summary.codes["wac"].complete, summary.codes["rcw"].index_held) == (True, False)


# -- limits ----------------------------------------------------------------------------------


async def test_a_run_stopped_partway_goes_on_where_it_stopped(roots, wac) -> None:
    wac.hold_index(roots[0], at=INDEXED)
    first = await _run(roots, wac, max_requests=2)
    assert first.paused == "the 2-request cap is spent"
    assert (first.degraded, first.complete) == (False, False)
    assert (first.codes["wac"].outstanding, first.codes["wac"].chapters_unlisted) == (1, 1)
    second = await _run(roots, wac, now=NOW + timedelta(hours=1))
    assert wac.asked() == ["314-55-010", "314-01", "314-01-005"]
    assert second.complete


async def test_the_days_cap_counts_listings_and_pages_and_not_the_indexs(roots, wac) -> None:
    wac.hold_index(roots[0], at=NOW)  # the same UTC day
    await _run(roots, wac, max_requests=2)
    summary = await _run(roots, wac, now=NOW + timedelta(hours=1), daily_cap=3)
    assert (summary.daily_used, summary.requests) == (2, 1)
    assert summary.paused == "the 3-request daily cap is spent"


async def test_the_indexs_own_cap_leaves_this_harvest_out(roots, wac) -> None:
    await _baseline(roots, wac)
    state = CodeState.load(_raw(roots), CODE)
    assert state.requests_on("2026-12-30") == 0
    assert state.chapter_listing_requests_on("2026-12-30") == 2


async def test_the_budget_stops_a_run(roots, wac) -> None:
    wac.hold_index(roots[0], at=INDEXED)
    ticks = iter(range(0, 10_000, 40))
    summary = await _run(roots, wac, budget_minutes=2, clock=lambda: next(ticks))
    assert summary.paused == "the 2-minute budget is spent"


async def test_the_guard_stops_a_run_of_listings_alone(roots, wac, monkeypatch) -> None:
    """A sweep that finds nothing changed records no page: its listings must ask the guard."""
    await _baseline(roots, wac)
    monkeypatch.setattr(harvest_module, "CHUNK", 1)
    wac.hold_index(roots[0], at=INDEXED + 2 * DAY, currency="January 6, 2027")
    summary = await _run(roots, wac, now=NOW + 2 * DAY, guard=lambda: "the pipeline is due")
    assert (summary.paused, summary.requests) == ("the pipeline is due", 1)


# -- faults ----------------------------------------------------------------------------------


async def test_a_page_cut_short_is_not_a_copy(roots, wac) -> None:
    wac.write("314-01-005", b"<html><body>WAC 314-01-0")
    wac.hold_index(roots[0], at=INDEXED)
    summary = await _run(roots, wac)
    assert summary.degraded
    assert summary.codes["wac"].error_ids == ["wac-section:314-01-005"]
    assert (summary.codes["wac"].captured, summary.codes["wac"].failing) == (2, 1)
    [failed] = [e for e in entries(_text(roots)) if e["status"] == "err"]
    assert "cut short" in failed["error"]
    assert failed["sha256"], "what was served is kept"


async def test_a_name_that_does_not_read_is_said_once(roots, wac) -> None:
    wac.strays = {"314-55": ["WAC  314 - 55 - Table.htm"]}
    wac.hold_index(roots[0], at=INDEXED)
    summary = await _run(roots, wac)
    assert summary.degraded
    assert summary.codes["wac"].unread_new == ["314-55: WAC  314 - 55 - Table.htm"]
    wac.hold_index(roots[0], at=INDEXED + 2 * DAY, currency="January 6, 2027")
    again = await _run(roots, wac, now=NOW + 2 * DAY)
    assert (again.degraded, again.codes["wac"].unread) == (False, 1)


async def test_a_section_the_digest_lists_without_a_file_is_counted(roots, wac) -> None:
    wac.no_file = {"314-55": ["314-55-880"]}
    wac.hold_index(roots[0], at=INDEXED)
    summary = await _run(roots, wac)
    assert (summary.codes["wac"].no_file, summary.codes["wac"].no_file_ids) == (1, ["314-55-880"])
    assert not summary.degraded


async def test_an_error_page_in_a_listings_place_is_asked_again(roots, wac) -> None:
    wac.broken = {"314-55": b"<html>Service unavailable</html>"}
    wac.hold_index(roots[0], at=INDEXED)
    summary = await _run(roots, wac)
    assert summary.degraded
    assert summary.codes["wac"].listing_error_ids == ["wac-chapter:314-55"]
    assert summary.codes["wac"].chapters_unlisted == 1
    wac.broken = {}
    assert (await _run(roots, wac, now=NOW + DAY)).complete


async def test_a_moved_chapter_whose_listing_fails_keeps_the_one_held(roots, wac) -> None:
    await _baseline(roots, wac)
    wac.write("314-55-010", page("314-55-010", "Amended."), at=NOW + DAY)
    wac.hold_index(roots[0], at=INDEXED + 2 * DAY)
    wac.broken = {"314-55": 500}
    summary = await _run(roots, wac, now=NOW + 2 * DAY)
    assert (summary.requests, summary.codes["wac"].sections, summary.degraded) == (1, 3, True)
    wac.broken = {}
    assert (await _run(roots, wac, now=NOW + 3 * DAY)).codes["wac"].changed == 1


@pytest.mark.parametrize("gone", [404, None])
async def test_a_directory_gone_or_empty_is_said_once_and_asked_every_night(
    roots, wac, gone
) -> None:
    """A directory missing for two nights may be the server's trouble, and what it holds is
    overwritten at the next publication: it is never given up on, nor called complete."""
    empty = b"<html><pre><A HREF='/Law/'>[To Parent Directory]</A><br><br></pre></html>"
    wac.broken = {"314-55": gone or empty}
    wac.hold_index(roots[0], at=INDEXED)
    first = await _run(roots, wac)
    assert (first.degraded, first.codes["wac"].listings_absent) == (True, ["wac-chapter:314-55"])
    second = await _run(roots, wac, now=NOW + DAY)
    assert (second.requests, second.degraded, second.complete) == (1, False, False)
    assert second.codes["wac"].listings_absent == ["wac-chapter:314-55"]
    wac.broken = {}
    third = await _run(roots, wac, now=NOW + 2 * DAY)
    assert (third.complete, third.codes["wac"].captured) == (True, 3)


async def test_a_listing_that_empties_does_not_take_its_sections_away(roots, wac) -> None:
    await _baseline(roots, wac)
    wac.dated["314-55"] = NOW + DAY
    wac.broken = {"314-55": b"<html><pre>[To Parent Directory]</pre></html>"}
    wac.hold_index(roots[0], at=INDEXED + 2 * DAY)
    summary = await _run(roots, wac, now=NOW + 2 * DAY)
    assert summary.codes["wac"].sections == 3


@pytest.mark.parametrize("status", [404, 500])
async def test_a_server_that_answers_no_listing_is_left_alone(roots, wac, status) -> None:
    for n in range(10, 20):
        wac.write(f"98-{n}-010")
    wac.broken = dict.fromkeys(wac.chapters, status)
    wac.hold_index(roots[0], at=INDEXED)
    summary = await _run(roots, wac)
    assert summary.requests == MAX_FAILURES_IN_A_ROW
    assert f"{MAX_FAILURES_IN_A_ROW} fetches in a row failed" in summary.codes["wac"].stopped


async def test_pages_that_fail_stop_the_run_though_their_listings_answer(roots, wac) -> None:
    for n in range(10, 20):
        wac.write(f"98-{n}-010")
    for files in wac.chapters.values():
        for served in files.values():
            served.status = 500
    wac.hold_index(roots[0], at=INDEXED)
    summary = await _run(roots, wac)
    assert summary.codes["wac"].errors == MAX_FAILURES_IN_A_ROW
    assert summary.codes["wac"].stopped == f"{MAX_FAILURES_IN_A_ROW} fetches in a row failed"


async def test_listings_known_to_fail_do_not_hold_up_the_rest(roots, wac) -> None:
    for n in range(10, 10 + MAX_FAILURES_IN_A_ROW):
        wac.write(f"01-{n}-010")
    wac.chapters = dict(sorted(wac.chapters.items()))
    wac.broken = {c: 500 for c in wac.chapters if c.startswith("01-")}
    wac.hold_index(roots[0], at=INDEXED)
    assert (await _run(roots, wac)).codes["wac"].new == 0
    summary = await _run(roots, wac, now=NOW + DAY)
    assert (summary.codes["wac"].stopped, summary.codes["wac"].new) == (None, 3)


async def test_a_missing_page_settles_only_while_its_folder_is_served(roots, wac) -> None:
    wac.hold_index(roots[0], at=INDEXED)
    del wac.files[wac.path("314-55-010")]
    first = await _run(roots, wac)
    assert (first.degraded, first.codes["wac"].absent) == (True, ["wac-section:314-55-010"])
    second = await _run(roots, wac, now=NOW + DAY)
    assert (second.degraded, second.codes["wac"].absent_settled) == (False, 1)
    assert wac.asked() == ["314-55-010", "314-55-005"]


async def test_a_cap_spent_partway_through_a_listing_pauses(roots, wac, no_backoff) -> None:
    wac.hold_index(roots[0], at=INDEXED)
    wac.broken = {"314-55": 503}
    summary = await _run(roots, wac, max_requests=2)
    assert summary.paused == "the 2-request cap is spent"
    assert not summary.degraded
    again = await _run(roots, wac, now=NOW + timedelta(hours=1), daily_cap=2)
    assert (again.daily_used, again.requests) == (2, 0)


async def test_a_dropped_connection_is_a_listings_failure(roots, wac, no_backoff) -> None:
    wac.hold_index(roots[0], at=INDEXED)
    wac.broken = {"314-55": httpx.ReadError("reset")}
    summary = await _run(roots, wac)
    assert (summary.codes["wac"].listing_errors, summary.codes["wac"].new) == (1, 1)


# -- the job ---------------------------------------------------------------------------------


def _context(roots, **over) -> JobContext:
    args = {"root": str(roots[0]), "text_root": str(roots[1])}
    args |= {"max_requests": None, "budget_minutes": None, **over}
    return JobContext(
        name="t",
        args=argparse.Namespace(**args),
        session=None,
        session_factory=None,
        dry_run=False,
    )


@pytest.fixture
def job(monkeypatch):
    """The job at :data:`NOW`, nothing else running."""
    clock = {"now": NOW}

    async def _sleep(seconds):
        clock["now"] += timedelta(seconds=seconds)

    monkeypatch.setattr(harvest_module, "_utc_now", lambda: clock["now"])
    monkeypatch.setattr(harvest_module, "_sleep", _sleep)
    monkeypatch.setattr(harvest_module, "pipeline_conflict", lambda *a, **k: None)
    return clock


async def test_the_job_takes_the_file_servers_lock(roots, wac, rcw, job) -> None:
    _hold(roots, rcw, wac, at=INDEXED)
    path = lock_path(roots[0])
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(path) as free:
        assert free
        result = await harvest_module._harvest_job(_context(roots))
    assert result.counters["skipped"] == "another job holds the file server's lock"
    assert result.resolved_exit_code() == EXIT_DEGRADED
    assert wac.requests == []
    assert job["now"] - NOW >= LOCK_WAIT
    assert (await harvest_module._harvest_job(_context(roots))).resolved_exit_code() == 0
    assert len(wac.requests) == 8


async def test_the_job_refuses_beside_the_pipeline_or_the_bill_text_nightly(
    roots, wac, job, monkeypatch
) -> None:
    wac.hold_index(roots[0], at=INDEXED)
    asked = []

    def _conflict(now, *, margin, service="usa-wa-pipeline.service", timer=None):
        asked.append(service)
        return f"{service} is running" if service == "usa-wa-bill-text.service" else None

    monkeypatch.setattr(harvest_module, "pipeline_conflict", _conflict)
    result = await harvest_module._harvest_job(_context(roots))
    assert result.counters["refused"] == "usa-wa-bill-text.service is running"
    assert asked == ["usa-wa-pipeline.service", "usa-wa-bill-text.service"]
    assert wac.requests == []


def test_the_cap_is_apart_from_the_indexs() -> None:
    assert DAILY_CAP == 8000
    assert index_module.DAILY_CAP == 1600
