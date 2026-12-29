"""The bill and amendment text harvest (#748): WSL's lists → plan → the file server → ``text/``."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, date, datetime, timedelta

import pytest
import respx
from amendment_fakes import Fetched
from bill_text_fakes import (
    LISTED,
    FakeFileServer,
    document,
    entries,
    hold_list,
    list_wire,
    served_at,
)

from clearinghouse_core.job import JobContext, JobResult
from clearinghouse_core.rawstore import RawStore
from clearinghouse_core.textstore import TextStore
from usa_wa_adapter_legislature.bill_text import harvest as harvest_module
from usa_wa_adapter_legislature.bill_text.coverage import BILL_TEXT_SOURCE_SLUG
from usa_wa_adapter_legislature.bill_text.harvest import (
    DAILY_CAP,
    MODE_HISTORY,
    MODE_NIGHTLY,
    harvest_text,
    pipeline_began,
    quiet_until,
)
from usa_wa_adapter_legislature.committee_actions.raw_backfill import exclusive_lock
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.ocrfiles import transport as transport_module
from usa_wa_adapter_legislature.ocrfiles.raw_harvest import lock_path
from usa_wa_adapter_legislature.text_capture import FOLDER_404S, MAX_FAILURES_IN_A_ROW

HOST = "lawfilesext.leg.wa.gov"
#: A nightly's start, and when that morning's pipeline fetched its lists.
NOW = datetime(2027, 1, 5, 8, 45, tzinfo=UTC)
LISTED_AT = datetime(2027, 1, 5, 8, 3, tzinfo=UTC)
OPEN = "2027-28"


@pytest.fixture
def server():
    fake = FakeFileServer()
    with respx.mock(assert_all_called=False) as router:
        router.route(host=HOST).mock(side_effect=fake.handler)
        yield fake


@pytest.fixture
def roots(tmp_path):
    return tmp_path / "raw", tmp_path / "text"


def _hold(roots, rows, *, biennium=OPEN, amendments=None, at=LISTED_AT) -> None:
    """Hold both lists; by default the amendments' names one document, with nothing to fetch."""
    if amendments is None:
        amendments = [document(biennium=biennium, document_class="Amendments", HtmUrl=None)]
    hold_list(roots[0], biennium, "Bills", rows, at=at)
    hold_list(roots[0], biennium, "Amendments", amendments, at=at)


async def _run(roots, *, mode=MODE_NIGHTLY, bienniums=(OPEN,), now=NOW, **over):
    return await harvest_text(*roots, mode=mode, bienniums=bienniums, now=lambda: now, **over)


def _text(roots) -> TextStore:
    return TextStore(roots[1], BILL_TEXT_SOURCE_SLUG)


async def test_every_listed_document_is_captured_with_its_row(roots, server) -> None:
    bill = document("1000")
    amendment = document("1000 AMH SMIT H1.1", document_class="Amendments")
    _hold(roots, [bill], amendments=[amendment])
    server.serve(bill, b"<html>\x93bill\x94</html>")
    server.serve(amendment, b"<html>amendment</html>")
    summary = await _run(roots)
    assert not summary.degraded
    counts = summary.bienniums[OPEN]
    assert (counts.listed, counts.new, counts.captured, counts.outstanding) == (2, 2, 2, 0)
    assert summary.requests == 2

    store = _text(roots)
    by_id = {e["resource_id"]: e for e in entries(store)}
    entry = by_id["bill-text:2027-28:Bills:1000"]
    assert store.read_object(entry["sha256"]) == b"<html>\x93bill\x94</html>"
    assert entry["sha256"] == hashlib.sha256(b"<html>\x93bill\x94</html>").hexdigest()
    assert entry["url"].startswith("https://")
    assert entry["requests"] == 1
    assert entry["provenance"] == "fetched"
    assert entry["mode"] == MODE_NIGHTLY
    assert entry["listed_modified"] == LISTED.isoformat()
    assert entry["last_modified"] == "Fri, 18 Dec 2026 18:58:22 GMT"
    assert entry["etag"]
    assert "if_modified_since" not in entry
    assert entry["list_fetched_at"] == "2027-01-05T08:03:00.000000Z"
    row = entry["listed_document"]
    assert set(row) == set(bill)
    assert (row["BillId"], row["HtmUrl"]) == ("HB 1000", bill["HtmUrl"])
    assert "bill-text:2027-28:Amendments:1000 AMH SMIT H1.1" in by_id


async def test_a_second_night_with_the_same_list_asks_for_nothing(roots, server) -> None:
    bill = document()
    _hold(roots, [bill])
    server.serve(bill)
    await _run(roots)
    again = await _run(roots, now=NOW + timedelta(hours=1))
    assert (again.requests, len(server.requests)) == (0, 1)
    assert len(_text(roots).manifest_paths()) == 1, "an idle night writes no manifest"


async def test_a_file_moved_out_of_the_store_is_fetched_again(roots, server) -> None:
    """How a damaged object is repaired (docs/RECOVERY.md): the store never overwrites one."""
    bill = document()
    _hold(roots, [bill])
    server.serve(bill, b"the bill")
    await _run(roots)
    store = _text(roots)
    path = store.object_path(hashlib.sha256(b"the bill").hexdigest())
    path.unlink()
    again = await _run(roots, now=NOW + timedelta(hours=1))
    assert (again.requests, again.degraded) == (1, False)
    assert "if-modified-since" not in server.requests[-1].headers
    assert path.is_file()
    assert (await _run(roots, now=NOW + timedelta(hours=2))).requests == 0


async def test_a_rewritten_file_is_a_second_version_and_the_first_stays(roots, server) -> None:
    before, after = document(), document(modified=LISTED + timedelta(days=30))
    _hold(roots, [before])
    server.serve(before, b"prefiled")
    await _run(roots)
    night = NOW + timedelta(days=30)
    _hold(roots, [after], at=night - timedelta(minutes=40))
    server.serve(after, b"introduced")
    summary = await _run(roots, now=night)
    assert server.requests[-1].headers["if-modified-since"] == "Fri, 18 Dec 2026 18:58:22 GMT"
    assert summary.bienniums[OPEN].changed == 1
    store = _text(roots)
    first, second = entries(store)
    assert store.read_object(first["sha256"]) == b"prefiled"
    assert store.read_object(second["sha256"]) == b"introduced"
    assert second["if_modified_since"] == first["last_modified"]


async def test_a_304_on_a_current_copy_settles_the_new_date(roots, server) -> None:
    """Rewritten between the list and the fetch: the held copy is already the new file."""
    rewritten = LISTED + timedelta(days=1)
    _hold(roots, [document()])
    server.serve(document(), b"new", modified=served_at(rewritten))
    await _run(roots)
    _hold(roots, [document(modified=rewritten)], at=LISTED_AT + timedelta(days=1))
    second = await _run(roots, now=NOW + timedelta(days=1))
    assert second.bienniums[OPEN].not_modified == 1
    entry = entries(_text(roots))[-1]
    assert (entry["status"], entry["not_modified"], entry["sha256"]) == ("skipped", True, None)
    assert entry["listed_modified"] == rewritten.isoformat()
    third = await _run(roots, now=NOW + timedelta(days=1, hours=1))
    assert third.requests == 0


async def test_a_server_behind_its_list_is_counted_and_asked_again(roots, server) -> None:
    _hold(roots, [document()])
    server.serve(document(), b"old")
    await _run(roots)
    late = LISTED + timedelta(days=1)
    _hold(roots, [document(modified=late)], at=LISTED_AT + timedelta(days=1))
    second = await _run(roots, now=NOW + timedelta(days=1))
    assert (second.bienniums[OPEN].lagging, second.degraded) == (1, False)
    _hold(roots, [document(modified=late)], at=LISTED_AT + timedelta(days=2))
    server.serve(document(modified=late), b"new")
    third = await _run(roots, now=NOW + timedelta(days=2))
    assert (third.bienniums[OPEN].lagging, third.bienniums[OPEN].changed) == (0, 1)


async def test_a_404_degrades_once_and_the_second_settles_it(roots, server) -> None:
    """The second is believed because the server still answers for a file it is known to hold."""
    held = document("1001")
    _hold(roots, [document(), held])
    server.serve(held)
    first = await _run(roots)
    assert first.degraded
    assert first.bienniums[OPEN].absent == ["bill-text:2027-28:Bills:1000"]
    second = await _run(roots, now=NOW + timedelta(hours=1))
    assert not second.degraded
    assert second.bienniums[OPEN].absent_settled == 1
    assert server.names()[-2:] == ["1000", "1001"]
    entry = entries(_text(roots))[-1]
    assert (entry["absent"], entry["requests"]) == (True, 2)
    assert entry["server_check"] == [{"url": entry["url"].replace("1000", "1001"), "answer": "304"}]
    third = await _run(roots, now=NOW + timedelta(hours=2))
    assert third.requests == 0
    assert third.bienniums[OPEN].absent_settled == 1


async def test_a_server_that_404s_everything_settles_nothing(roots, server) -> None:
    """A moved or broken path answers 404 for every file, held ones too. No night of that may
    mark a document absent, or it would never be asked for again."""
    held = document("0999")
    rows = [document(str(n)) for n in range(1000, 1020)]
    _hold(roots, [held])
    server.serve(held)
    await _run(roots)
    _hold(roots, [held, *rows], at=LISTED_AT + timedelta(hours=1))
    server.files.clear()
    for night in (1, 2, 3):
        before = len(server.requests)
        summary = await _run(roots, now=NOW + timedelta(days=night))
        assert summary.degraded
        assert "404" in summary.paused
        assert summary.bienniums[OPEN].absent_settled == 0
        assert len(server.requests) - before <= 2 * MAX_FAILURES_IN_A_ROW
    for row in [held, *rows]:
        server.serve(row)
    healed = await _run(roots, now=NOW + timedelta(days=12))
    assert healed.bienniums[OPEN].captured == 21


async def test_one_broken_folder_isnt_vouched_for_by_another(roots, server) -> None:
    amendment = document("1000 AMH A 1", document_class="Amendments")
    lost = document("1000 AMH B 2", document_class="Amendments")
    bill = document("1000")
    _hold(roots, [bill], amendments=[amendment, lost])
    server.serve(bill)
    server.serve(amendment)
    await _run(roots)
    del server.files[amendment["HtmUrl"].removeprefix("http://lawfilesext.leg.wa.gov")]
    server.serve(document("1001"))
    _hold(roots, [bill, document("1001")], amendments=[amendment, lost])
    second = await _run(roots, now=NOW + timedelta(hours=1))
    assert second.degraded
    assert second.bienniums[OPEN].absent_settled == 0


async def test_a_404_in_a_folder_with_nothing_held_takes_a_week_to_settle(roots, server) -> None:
    """No file there can vouch for the folder: only time can, while the server is up elsewhere."""
    bill, lost = document("1000"), document("1000 AMH B 2", document_class="Amendments")
    server.serve(bill)
    settled = []
    for night in range(8):
        _hold(roots, [bill], amendments=[lost], at=LISTED_AT + timedelta(days=night))
        summary = await _run(roots, now=NOW + timedelta(days=night))
        assert summary.paused is None
        settled.append(summary.bienniums[OPEN].absent_settled)
        assert summary.degraded == (settled[-1] == 0)
    assert settled == [0, 0, 0, 0, 0, 0, 1, 1]
    assert server.names().count("1000 AMH B 2") == 7


@pytest.mark.parametrize("interleaved", [False, True])
async def test_a_missing_folder_costs_a_run_little(roots, server, interleaved) -> None:
    """Thousands of files may be listed in it: a few 404s a run, and on to the rest. Served files
    of another folder in between make no difference."""
    bill = document("1000")
    lost = [document(f"{n} AMH A", document_class="Amendments") for n in range(1000, 1200)]
    old = document("1", modified=LISTED - timedelta(days=90))
    _hold(roots, [bill], at=LISTED_AT - timedelta(days=1))
    server.serve(bill)
    server.serve(old)
    others = []
    if interleaved:
        for n, row in enumerate(lost):
            row["HtmLastModifiedDate"] = LISTED - timedelta(minutes=2 * n)
            others.append(document(str(2000 + n), modified=LISTED - timedelta(minutes=2 * n + 1)))
            server.serve(others[-1])
    await _run(roots, now=NOW - timedelta(days=1))
    for night in range(2):
        _hold(roots, [bill, old, *others], amendments=lost, at=LISTED_AT + timedelta(days=night))
        before = len(server.requests)
        summary = await _run(roots, now=NOW + timedelta(days=night))
        missing = [p for p in server.paths()[before:] if "/Amendments/" in p]
        assert len(missing) == FOLDER_404S
        assert len(server.requests) - before <= 2 * FOLDER_404S + len(others) + 1
        assert (summary.paused, summary.degraded, summary.complete) == (None, True, False)
        assert summary.bienniums[OPEN].captured == 2 + len(others), "the rest is fetched"
        assert summary.bienniums[OPEN].outstanding == 180
    assert len(set(server.names())) == 2 + len(others) + 40, "each run asks for others of it"


async def test_a_working_folder_isnt_dropped_for_its_missing_files(roots, server) -> None:
    """25 new amendments still missing, with a served bill after each: one held amendment shows
    the folder works, so the one listed last is fetched the same night."""
    held = document("1 AMH A", document_class="Amendments")
    server.serve(held)
    _hold(roots, [], amendments=[held], at=LISTED_AT - timedelta(days=1))
    await _run(roots, now=NOW - timedelta(days=1))
    bills, gone = [], []
    for n in range(25):
        at = LISTED - timedelta(minutes=2 * n)
        gone.append(document(f"{n} AMS B", document_class="Amendments", modified=at))
        bills.append(document(str(n), modified=at - timedelta(minutes=1)))
        server.serve(bills[-1])
    last = document("9 AMH Z", document_class="Amendments", modified=LISTED - timedelta(days=1))
    server.serve(last)
    _hold(roots, bills, amendments=[held, *gone, last])
    counts = (await _run(roots)).bienniums[OPEN]
    assert (counts.captured, counts.outstanding) == (27, 0)


async def test_a_folders_missing_files_dont_stand_before_its_others(roots, server) -> None:
    held = document("1 AMH A", document_class="Amendments")
    gone = [document(str(n)) for n in range(1000, 1030)]
    there = document("1", modified=LISTED - timedelta(days=9))
    server.serve(held)
    server.serve(there)
    _hold(roots, [], amendments=[held], at=LISTED_AT - timedelta(days=1))
    await _run(roots, now=NOW - timedelta(days=1))
    left = []
    for night in range(2):
        _hold(roots, [*gone, there], amendments=[held], at=LISTED_AT + timedelta(days=night))
        summary = await _run(roots, now=NOW + timedelta(days=night))
        left.append((summary.bienniums[OPEN].outstanding, summary.bienniums[OPEN].captured))
    assert left == [(11, 1), (0, 2)]


async def test_a_404_whose_folder_is_in_trouble_rests_too(roots, server) -> None:
    good = document("1000")
    lost, *held = (
        document(n, document_class="Amendments") for n in ("1 AMH A", "2 AMH B", "3 AMH C", "4 D")
    )
    _hold(roots, [good], amendments=[lost, *held])
    for row in (good, *held):
        server.serve(row)
    await _run(roots)
    for row in held:
        server.serve(row, status=500)
    asked = []
    for night in range(1, 8):
        _hold(roots, [good], amendments=[lost, *held], at=LISTED_AT + timedelta(days=night))
        await _run(roots, now=NOW + timedelta(days=night))
        asked.append(server.names().count("1 AMH A"))
    assert asked == [2, 3, 4, 5, 5, 5, 5]


async def test_a_withdrawn_file_doesnt_vouch_against_itself(roots, server) -> None:
    """The only file held in its folder: asking for it again proves nothing about the server."""
    bill, gone = document("1000"), document("1000 AMH A 1", document_class="Amendments")
    _hold(roots, [bill], amendments=[gone])
    server.serve(bill)
    server.serve(gone)
    await _run(roots)
    server.files.pop(gone["HtmUrl"].removeprefix("http://lawfilesext.leg.wa.gov"))
    moved = {**gone, "HtmLastModifiedDate": LISTED + timedelta(days=1)}
    for night in (1, 2, 3):
        _hold(roots, [bill], amendments=[moved], at=LISTED_AT + timedelta(days=night))
        assert (await _run(roots, now=NOW + timedelta(days=night))).paused is None


async def test_a_lone_failing_document_drops_to_once_a_week_too(roots, server) -> None:
    """Nothing else is due, so a held file is asked for to tell its trouble from an outage."""
    good, bad = document("1000"), document("9")
    server.serve(good)
    _hold(roots, [good], at=LISTED_AT - timedelta(days=1))
    await _run(roots, now=NOW - timedelta(days=1))
    server.serve(bad, status=500)
    asked = []
    for night in range(7):
        _hold(roots, [good, bad], at=LISTED_AT + timedelta(days=night))
        await _run(roots, now=NOW + timedelta(days=night))
        asked.append(server.names().count("9"))
    assert asked == [1, 2, 3, 4, 4, 4, 4]


async def test_one_held_file_in_trouble_doesnt_stop_the_run(roots, server) -> None:
    gone, first, newest = document("1000"), document("1001"), document("1002")
    _hold(roots, [gone, first, newest])
    server.serve(first)
    server.serve(newest)
    await _run(roots)
    server.serve(newest, status=500)
    second = await _run(roots, now=NOW + timedelta(hours=1))
    assert (second.paused, second.bienniums[OPEN].absent_settled) == (None, 1)


async def test_many_missing_files_on_a_healthy_server_dont_stop_the_run(roots, server) -> None:
    held, gone = document("0999"), [document(str(n)) for n in range(1000, 1012)]
    last = document("2000", modified=LISTED - timedelta(days=1))
    _hold(roots, [held])
    server.serve(held)
    await _run(roots)
    _hold(roots, [held, *gone, last], at=LISTED_AT + timedelta(hours=1))
    server.serve(last)
    summary = await _run(roots, now=NOW + timedelta(days=1))
    assert summary.paused is None
    assert (summary.bienniums[OPEN].captured, len(summary.bienniums[OPEN].absent)) == (2, 12)


async def test_a_404_with_no_request_left_to_check_it_settles_nothing(roots, server) -> None:
    held = document("1001")
    _hold(roots, [document(), held])
    server.serve(held)
    await _run(roots)
    second = await _run(roots, now=NOW + timedelta(hours=1), max_requests=1)
    assert second.requests == 1
    assert "cap" in second.paused
    assert second.bienniums[OPEN].absent_settled == 0
    assert entries(_text(roots))[-1]["requests"] == 1, "what was sent is on the record"


async def test_a_failed_fetch_is_contained_and_asked_again(roots, server) -> None:
    bad, good = document("1000"), document("1001")
    _hold(roots, [bad, good])
    server.serve(bad, status=500)
    server.serve(good)
    summary = await _run(roots)
    assert summary.degraded
    counts = summary.bienniums[OPEN]
    assert (counts.errors, counts.captured) == (1, 1)
    assert counts.error_ids == ["bill-text:2027-28:Bills:1000"]
    server.serve(bad)
    assert not (await _run(roots, now=NOW + timedelta(hours=1))).degraded


async def test_an_answer_that_isnt_a_file_is_not_a_version(roots, server) -> None:
    """A page served with 200 in a file's place sends no ``Last-Modified``: every file does."""
    _hold(roots, [document()])
    server.serve(document(), b"<html>Down for maintenance</html>", dated=False)
    summary = await _run(roots)
    assert summary.bienniums[OPEN].errors == 1
    [entry] = entries(_text(roots))
    assert entry["status"] == "err"
    assert "Last-Modified" in entry["error"]
    assert _text(roots).latest() == {}


async def test_a_server_that_only_fails_is_left_alone(roots, server) -> None:
    rows = [document(str(n)) for n in range(1000, 1020)]
    _hold(roots, rows)
    for row in rows:
        server.serve(row, status=500)
    summary = await _run(roots)
    assert summary.requests == MAX_FAILURES_IN_A_ROW
    assert "in a row" in summary.paused
    assert summary.degraded


async def test_files_that_always_fail_dont_hold_the_rest(roots, server) -> None:
    """Five of them in a row on every run would stop history at their biennium for good."""
    bad = [document(str(n), biennium="2025-26") for n in range(1000, 1005)]
    old = document("1", biennium="2023-24")
    _hold(roots, bad, biennium="2025-26")
    _hold(roots, [old], biennium="2023-24")
    for row in bad:
        server.serve(row, status=500)
    server.serve(old)
    walk = {"mode": MODE_HISTORY, "bienniums": ("2025-26", "2023-24")}
    first = await _run(roots, **walk)
    assert "in a row" in first.paused
    second = await _run(roots, now=NOW + timedelta(days=1), **walk)
    assert second.paused is None
    assert second.bienniums["2023-24"].captured == 1
    assert (second.bienniums["2025-26"].failing, second.complete) == (5, False)


async def test_an_outage_doesnt_put_a_new_bill_off(roots, server) -> None:
    """Nights when the server answered nothing say nothing about one document."""
    _hold(roots, [document()])
    server.serve(document(), status=503)
    for night in range(6):
        await _run(roots, now=NOW + timedelta(days=night))
    server.serve(document())
    healed = await _run(roots, now=NOW + timedelta(days=6))
    assert healed.bienniums[OPEN].captured == 1


async def test_a_document_failing_beside_others_drops_to_once_a_week(roots, server) -> None:
    bad = document("9")
    server.serve(bad, status=500)
    asked = []
    for night in range(8):
        fresh = document(str(1000 + night))
        server.serve(fresh)
        _hold(roots, [bad, fresh], at=LISTED_AT + timedelta(days=night))
        summary = await _run(roots, now=NOW + timedelta(days=night))
        asked.append(server.names().count("9"))
        assert summary.bienniums[OPEN].failing == 1, "still counted while it rests"
    assert asked == [1, 2, 3, 4, 4, 4, 4, 4]


async def test_the_answer_that_stops_a_run_is_still_recorded(roots, server, monkeypatch) -> None:
    """Alone in its manifest, it was once dropped, and its requests left out of the day's count."""
    monkeypatch.setattr(transport_module, "_backoff", [(0.0, 0.0)])
    _hold(roots, [document()])
    server.serve(document(), fail_first=9)
    summary = await _run(roots, max_requests=1)
    assert summary.requests == 1
    again = await _run(roots, now=NOW + timedelta(hours=1), max_requests=1)
    assert again.daily_used == 1


async def test_a_run_says_when_nothing_is_left(roots, server) -> None:
    """The operator retires history on this, so a pause or a gap must not read as done."""
    rows = {b: document("1", biennium=b) for b in ("2025-26", "2023-24")}
    for biennium, row in rows.items():
        _hold(roots, [row], biennium=biennium)
        server.serve(row)
    walk = {"mode": MODE_HISTORY, "bienniums": tuple(rows)}
    paused = await _run(roots, max_requests=1, **walk)
    assert (paused.complete, paused.paused is None) == (False, False)
    done = await _run(roots, now=NOW + timedelta(hours=1), **walk)
    assert (done.complete, done.paused) == (True, None)


async def test_the_nightlys_share_is_kept_back(roots, server) -> None:
    rows = [document(str(n)) for n in range(1000, 1005)]
    _hold(roots, rows)
    for row in rows:
        server.serve(row)
    summary = await _run(roots, daily_cap=5, reserve=lambda state: 2)
    assert summary.requests == 3
    assert "2 kept for the nightly" in summary.paused


async def test_the_run_cap_leaves_the_rest_for_the_next(roots, server) -> None:
    rows = [
        document(str(n), modified=LISTED + timedelta(hours=n - 1000)) for n in range(1000, 1005)
    ]
    _hold(roots, rows)
    for row in rows:
        server.serve(row)
    summary = await _run(roots, max_requests=3)
    assert server.names() == ["1004", "1003", "1002"], "newest list date first"
    assert (summary.requests, summary.bienniums[OPEN].outstanding) == (3, 2)
    assert "3-request cap" in summary.paused
    assert not summary.degraded
    await _run(roots, now=NOW + timedelta(hours=1))
    assert sorted(server.names()) == ["1000", "1001", "1002", "1003", "1004"]


async def test_both_modes_share_the_days_cap_retries_included(roots, server, monkeypatch) -> None:
    monkeypatch.setattr(transport_module, "_backoff", [(0.0, 0.0)])
    rows = [document(str(n)) for n in range(1000, 1004)]
    _hold(roots, rows)
    for row in rows:
        server.serve(row)
    server.serve(rows[0], fail_first=1)
    first = await _run(roots, daily_cap=3, max_requests=2)
    assert first.requests == 2
    second = await _run(roots, daily_cap=3, mode=MODE_HISTORY, now=NOW + timedelta(hours=5))
    assert (second.daily_used, second.requests) == (2, 1)
    assert "daily cap" in second.paused
    third = await _run(roots, daily_cap=3, now=NOW + timedelta(hours=6))
    assert third.requests == 0
    tomorrow = await _run(roots, daily_cap=3, now=NOW + timedelta(days=1))
    assert tomorrow.daily_used == 0


async def test_the_time_budget_pauses_the_run(roots, server) -> None:
    rows = [document(str(n)) for n in range(1000, 1004)]
    _hold(roots, rows)
    for row in rows:
        server.serve(row)
    ticks = iter(range(0, 10_000, 40))
    summary = await _run(roots, budget_minutes=1, clock=lambda: next(ticks))
    assert "budget" in summary.paused
    assert summary.bienniums[OPEN].outstanding > 0


async def test_the_guard_pauses_a_history_run(roots, server) -> None:
    rows = [document(str(n)) for n in range(1000, 1004)]
    _hold(roots, rows)
    for row in rows:
        server.serve(row)
    ticks = iter(range(0, 100_000, 61))
    summary = await _run(
        roots,
        mode=MODE_HISTORY,
        budget_minutes=10_000,
        guard=lambda: "usa-wa-pipeline.timer starts at 08:00Z",
        clock=lambda: next(ticks),
    )
    assert summary.paused == "usa-wa-pipeline.timer starts at 08:00Z"
    assert not summary.degraded
    assert len(entries(_text(roots))) == len(server.requests) >= 1, "what was fetched is recorded"


async def test_a_biennium_is_finished_before_the_next_starts(roots, server) -> None:
    newer = [document(str(n), biennium="2025-26") for n in (1000, 1001)]
    older = [
        document(str(n), biennium="2023-24", modified=LISTED + timedelta(days=9)) for n in (1,)
    ]
    for biennium, rows in (("2025-26", newer), ("2023-24", older)):
        _hold(roots, rows, biennium=biennium)
        for row in rows:
            server.serve(row)
    summary = await _run(roots, mode=MODE_HISTORY, bienniums=("2025-26", "2023-24"))
    assert [p.split("/")[2] for p in server.paths()] == ["2025-26", "2025-26", "2023-24"]
    assert list(summary.bienniums) == ["2025-26", "2023-24"]


async def test_a_row_off_the_file_server_is_an_error_and_never_asked(roots, server) -> None:
    good = document("1001")
    _hold(roots, [document(HtmUrl="https://app.leg.wa.gov/x.htm"), good])
    server.serve(good)
    summary = await _run(roots)
    counts = summary.bienniums[OPEN]
    assert (counts.unreadable_rows, counts.captured, summary.degraded) == (1, 1, True)
    assert server.names() == ["1001"]


async def test_a_bad_row_is_reported_once(roots, server) -> None:
    """Closed lists never change: an alert every day would bury a real one."""
    bad = document(HtmUrl="https://app.leg.wa.gov/x.htm")
    _hold(roots, [bad])
    first = await _run(roots)
    assert (first.degraded, first.daily_used, first.requests) == (True, 0, 0)
    [entry] = entries(_text(roots))
    assert (entry["unreadable"], entry["requests"]) == (True, 0)
    assert entry["url"] == "https://app.leg.wa.gov/x.htm"
    second = await _run(roots, now=NOW + timedelta(hours=1))
    assert (second.degraded, second.bienniums[OPEN].unreadable_rows) == (False, 1)
    fixed = document()
    _hold(roots, [fixed], at=LISTED_AT + timedelta(days=1))
    server.serve(fixed)
    third = await _run(roots, now=NOW + timedelta(days=1))
    assert third.bienniums[OPEN].captured == 1


async def test_the_recorded_server_answers_a_file_then_a_304(roots, wsl_vcr) -> None:
    """#748's probe of HB 1000 (2027-28), 2026-12-22: the whole file, then a 304 by date, which
    repeats no ``Last-Modified``."""
    listed = datetime(2026, 12, 18, 10, 58, 22, 797000)
    moved = listed + timedelta(minutes=5)
    _hold(roots, [document("1000", modified=listed)])
    with wsl_vcr.use_cassette("bill_text_hb_1000_2027-28.yaml") as recorded:
        first = await _run(roots)
        _hold(roots, [document("1000", modified=moved)], at=LISTED_AT + timedelta(days=1))
        second = await _run(roots, now=NOW + timedelta(days=1))
        assert recorded.all_played
    assert (first.bienniums[OPEN].new, second.bienniums[OPEN].not_modified) == (1, 1)
    assert second.bienniums[OPEN].lagging == 1, "the list moved, and the file didn't"
    whole, not_modified = entries(_text(roots))
    assert whole["last_modified"] == not_modified["if_modified_since"]
    assert "last_modified" not in not_modified
    assert b"HOUSE BILL 1000" in _text(roots).read_object(whole["sha256"])


# --- the lists ------------------------------------------------------------------------------


class _WSL:
    """``LegislativeDocumentService``: answers both lists for any biennium not in ``faults``."""

    def __init__(self, faults: set[str] = frozenset()) -> None:
        self.calls: list[tuple[str, str]] = []
        self.faults = faults
        self.rows: dict[tuple[str, str], list[dict]] = {}

    def _answer(self, kind: str, biennium: str) -> Fetched:
        self.calls.append((kind, biennium))
        if biennium in self.faults:
            raise RuntimeError("faulted")
        listed = document(biennium=biennium, document_class=kind, HtmUrl=None)
        rows = self.rows.get((kind, biennium), [listed])  # by default nothing to fetch
        return Fetched(rows, list_wire(rows))

    async def fetch_bill_documents(self, biennium: str) -> Fetched:
        return self._answer("Bills", biennium)

    async def fetch_amendment_documents(self, biennium: str) -> Fetched:
        return self._answer("Amendments", biennium)


async def test_history_fetches_a_missing_list_once_into_the_raw_store(roots, server) -> None:
    wsl = _WSL()
    row = document("1", biennium="2019-20")
    wsl.rows[("Bills", "2019-20")] = [row]
    server.serve(row)
    summary = await _run(roots, mode=MODE_HISTORY, bienniums=("2019-20",), wsl=wsl)
    assert summary.bienniums["2019-20"].captured == 1
    assert {"bill-documents:2019-20", "amendment-documents:2019-20"} == set(
        RawStore(roots[0], WSL_SOURCE_SLUG).latest()
    )
    await _run(roots, mode=MODE_HISTORY, bienniums=("2019-20",), wsl=wsl, now=NOW)
    assert wsl.calls == [("Bills", "2019-20"), ("Amendments", "2019-20")]


async def test_a_list_wsl_refuses_degrades_and_the_other_still_runs(roots, server) -> None:
    hold_list(roots[0], "2019-20", "Bills", [document("1", biennium="2019-20")], at=LISTED_AT)
    server.serve(document("1", biennium="2019-20"))
    wsl = _WSL(faults={"2019-20"})
    summary = await _run(roots, mode=MODE_HISTORY, bienniums=("2019-20",), wsl=wsl)
    assert summary.degraded
    assert summary.bienniums["2019-20"].lists["Amendments"] == "failed"
    assert summary.bienniums["2019-20"].captured == 1


async def test_an_empty_list_for_a_closed_biennium_is_not_the_end_of_it(roots, server) -> None:
    """A closed biennium had documents: one empty answer is more likely an outage."""
    wsl = _WSL()
    wsl.rows[("Bills", "2019-20")] = []
    summary = await _run(roots, mode=MODE_HISTORY, bienniums=("2019-20",), wsl=wsl)
    assert summary.bienniums["2019-20"].lists == {"Bills": "empty", "Amendments": "fetched"}
    assert (summary.degraded, summary.complete) == (True, False)


async def test_an_empty_list_is_believed_on_a_second_day(roots, server) -> None:
    """Fetches are stamped by the real clock, so the first day is one safely past."""
    wsl = _WSL()
    wsl.rows[("Bills", "2019-20")] = []
    walk = {"mode": MODE_HISTORY, "bienniums": ("2019-20",), "wsl": wsl}
    for hour in (8, 13):  # two answers on one day are one outage
        hold_list(roots[0], "2019-20", "Bills", [], at=datetime(2026, 6, 1, hour, tzinfo=UTC))
    second_day = await _run(roots, **walk)
    assert wsl.calls.count(("Bills", "2019-20")) == 1
    assert (second_day.degraded, second_day.bienniums["2019-20"].lists["Bills"]) == (
        False,
        "fetched",
    )
    after = await _run(roots, **walk)
    assert after.bienniums["2019-20"].lists["Bills"] == "held"
    assert wsl.calls.count(("Bills", "2019-20")) == 1


async def test_no_list_is_fetched_once_the_day_is_spent(roots, server) -> None:
    wsl = _WSL()
    summary = await _run(roots, mode=MODE_HISTORY, bienniums=("2019-20",), wsl=wsl, daily_cap=0)
    assert wsl.calls == []
    assert "daily cap" in summary.paused


async def test_history_waits_its_turn_behind_another_wsl_backfill(roots, server) -> None:
    raw = RawStore(roots[0], WSL_SOURCE_SLUG)
    raw.source_dir.mkdir(parents=True)
    wsl = _WSL()
    with exclusive_lock(raw.source_dir / ".wsl-backfill.lock"):
        summary = await _run(roots, mode=MODE_HISTORY, bienniums=("2019-20",), wsl=wsl)
    assert wsl.calls == []
    assert "backfill" in summary.paused


# --- the job --------------------------------------------------------------------------------


@pytest.fixture
def job(roots, server, monkeypatch):
    """The job on a fake clock: ``sleep`` advances it, and the host's units are idle."""

    class Host:
        now = NOW
        slept: list[float] = []
        pipeline = "inactive"
        conflicts: dict[str, str] = {}
        on_sleep = None
        wsl = _WSL()

        async def sleep(self, seconds: float) -> None:
            self.slept.append(seconds)
            self.now += timedelta(seconds=seconds)
            if self.on_sleep:
                self.on_sleep()

        async def run(self, **over):
            args = {
                "mode": MODE_NIGHTLY,
                "biennium": None,
                "max_requests": None,
                "budget_minutes": None,
                "root": str(roots[0]),
                "text_root": str(roots[1]),
            }
            ctx = JobContext(
                name="t",
                args=argparse.Namespace(**{**args, **over}),
                session=None,
                session_factory=None,
                dry_run=False,
            )
            return await harvest_module._harvest_job(ctx)

    host = Host()
    host.slept, host.conflicts, host.wsl = [], {}, _WSL()
    host.monkeypatch = monkeypatch
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    monkeypatch.setattr(harvest_module, "_utc_now", lambda: host.now)
    monkeypatch.setattr(harvest_module, "_sleep", host.sleep)
    monkeypatch.setattr(harvest_module, "_pipeline_state", lambda: host.pipeline)
    monkeypatch.setattr(harvest_module, "WSLClient", lambda service: host.wsl)
    monkeypatch.setattr(
        harvest_module,
        "pipeline_conflict",
        lambda now, *, margin, service="usa-wa-pipeline.service", timer=None: host.conflicts.get(
            service
        ),
    )
    return host


async def test_the_nightly_takes_the_filing_biennium(roots, server, job) -> None:
    _hold(roots, [document()])
    server.serve(document())
    result = await job.run()
    assert result.outcome == "ok"
    assert list(result.counters["bienniums"]) == [OPEN]
    assert job.wsl.calls == [], "the nightly's lists are the pipeline's"
    assert job.slept == []


async def test_the_nightly_waits_for_a_running_pipelines_lists(roots, server, job) -> None:
    yesterday = LISTED_AT - timedelta(days=1)
    _hold(roots, [document()], at=yesterday)
    server.serve(document())
    job.pipeline = "activating"

    def land() -> None:
        if len(job.slept) == 3:
            _hold(roots, [document()], at=job.now)

    job.on_sleep = land
    result = await job.run()
    assert len(job.slept) == 3
    assert result.outcome == "ok"


async def test_after_a_reboot_the_nightly_waits_for_the_pipeline_to_start(
    roots, server, job
) -> None:
    """Both timers catch up at boot, each after its own random delay."""
    _hold(roots, [document()], at=LISTED_AT - timedelta(days=1))
    server.serve(document())

    def boot() -> None:
        job.pipeline = "activating" if len(job.slept) >= 8 else "inactive"
        if len(job.slept) == 12:
            _hold(roots, [document()], at=job.now)

    job.on_sleep = boot
    result = await job.run()
    assert (len(job.slept), result.outcome) == (12, "ok")


async def test_a_pipeline_that_died_before_its_lists_isnt_waited_for_again(
    roots, server, job
) -> None:
    _hold(roots, [document()], at=LISTED_AT - timedelta(days=1))
    server.serve(document())
    job.pipeline = "activating"
    job.on_sleep = lambda: setattr(job, "pipeline", "failed")
    assert (await job.run()).outcome == "degraded"
    assert len(job.slept) == 1


async def test_history_leaves_the_nightly_what_it_still_needs(roots, server, job) -> None:
    """A nightly started again in the evening must not find the day spent."""
    kept = []

    async def _harvest(*args, reserve, **kwargs):
        kept.append(reserve(harvest_module.TextState()))
        return harvest_module.TextHarvestSummary(mode=MODE_HISTORY, max_requests=1)

    job.monkeypatch.setattr(harvest_module, "harvest_text", _harvest)
    await job.run(mode=MODE_HISTORY)
    _hold(roots, [document("1000"), document("1001")])
    await job.run(mode=MODE_HISTORY)
    job.now = NOW.replace(day=6, hour=1)
    await job.run(mode=MODE_HISTORY)
    assert kept == [1000, 2, 1000], "its whole share until this morning's lists are in"


async def test_a_stale_list_is_worked_from_and_reported(roots, server, job) -> None:
    """A stale list would otherwise look like a quiet night."""
    _hold(roots, [document()], at=LISTED_AT - timedelta(days=1))
    server.serve(document())
    result = await job.run()
    assert result.outcome == "degraded"
    counts = result.counters["bienniums"][OPEN]
    assert counts["lists"] == {"Bills": "stale", "Amendments": "stale"}
    assert counts["captured"] == 1


async def test_a_list_refused_as_not_open_yet_is_no_fault(roots, server, job) -> None:
    hold_list(roots[0], OPEN, "Bills", [document()], at=LISTED_AT)
    hold_list(roots[0], OPEN, "Amendments", None, at=LISTED_AT)
    server.serve(document())
    result = await job.run()
    assert result.outcome == "ok"
    assert result.counters["bienniums"][OPEN]["lists"] == {
        "Bills": "fresh",
        "Amendments": "not-open",
    }


async def test_a_held_list_wsl_faulted_on_this_morning_is_stale(roots, server, job) -> None:
    _hold(roots, [document()], at=LISTED_AT - timedelta(days=1))
    server.serve(document())
    hold_list(roots[0], OPEN, "Bills", None, at=LISTED_AT)
    hold_list(roots[0], OPEN, "Amendments", [], at=LISTED_AT)
    result = await job.run()
    assert result.outcome == "degraded"
    assert result.counters["bienniums"][OPEN]["lists"]["Bills"] == "stale"


async def test_a_pipeline_that_never_finishes_isnt_waited_for_forever(roots, server, job) -> None:
    _hold(roots, [document()], at=LISTED_AT - timedelta(days=1))
    server.serve(document())
    job.pipeline = "activating"
    result = await job.run()
    assert result.outcome == "degraded"
    assert sum(job.slept) <= harvest_module.LIST_WAIT.total_seconds() + 60


async def test_a_held_lock_is_waited_for_then_reported(roots, server, job) -> None:
    _hold(roots, [document()])
    path = lock_path(roots[0])
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(path):
        result = await job.run()
    assert result.outcome == "degraded"
    assert "lock" in result.counters["skipped"]
    assert 540 <= sum(job.slept) <= 660
    assert server.requests == []


async def test_history_starts_with_2025_26_and_walks_back(roots, server, job) -> None:
    result = await job.run(mode=MODE_HISTORY)
    assert result.outcome == "ok"
    visited = list(result.counters["bienniums"])
    assert (visited[0], visited[1], visited[-1], len(visited)) == (
        "2025-26",
        "2023-24",
        "1991-92",
        18,
    )


async def test_history_adopts_the_recorded_lists_instead_of_asking(roots, server, job) -> None:
    raw = RawStore(roots[0], WSL_SOURCE_SLUG)
    run = raw.open_run()
    run.record(
        "research:719:ldoc_all_2025-26_bills", list_wire([]), url="https://x/", fetched_at=LISTED_AT
    )
    run.close()
    result = await job.run(mode=MODE_HISTORY, biennium=["2025-26"])
    assert job.wsl.calls == [("Amendments", "2025-26")]
    assert "bill-documents:2025-26" in raw.latest()
    assert result.outcome == "ok"


@pytest.mark.parametrize("service", ["usa-wa-pipeline.service", "usa-wa-bill-text.service"])
async def test_history_wont_start_beside_the_nightlies(roots, server, job, service) -> None:
    """Loud: at 13:30 neither should be near, and an unreadable schedule would otherwise be a
    history that silently never runs."""
    job.conflicts = {service: f"{service} is activating"}
    result = await job.run(mode=MODE_HISTORY)
    assert result.outcome == "degraded"
    assert result.counters["refused"] == f"{service} is activating"
    assert (server.requests, job.wsl.calls) == ([], [])


async def test_history_is_quiet_during_the_2027_session(roots, server, job) -> None:
    job.now = datetime(2027, 2, 1, 13, 30, tzinfo=UTC)
    result = await job.run(mode=MODE_HISTORY)
    assert result.outcome == "ok"
    assert "2027-04-25" in result.counters["refused"]
    assert (server.requests, job.wsl.calls) == ([], [])


@pytest.mark.parametrize(
    ("day", "until"),
    [
        (date(2027, 1, 10), None),
        (date(2027, 1, 11), date(2027, 4, 25)),
        (date(2027, 4, 25), date(2027, 4, 25)),
        (date(2027, 4, 26), None),
    ],
)
def test_the_quiet_period_is_the_owners(day, until) -> None:
    assert quiet_until(day) == until


def test_the_pipeline_begins_at_08_00() -> None:
    assert pipeline_began(NOW) == datetime(2027, 1, 5, 8, tzinfo=UTC)
    early = datetime(2027, 1, 5, 7, 59, tzinfo=UTC)
    assert pipeline_began(early) == datetime(2027, 1, 4, 8, tzinfo=UTC)


def test_the_caps_are_the_owners() -> None:
    """Approved 2026-12-22: 5,000 requests a day, the nightly's up to 1,000 included."""
    assert DAILY_CAP == 5000
    assert harvest_module.DEFAULT_MAX_REQUESTS == {MODE_NIGHTLY: 1000, MODE_HISTORY: 5000}


@pytest.mark.parametrize(
    ("argv", "slug"),
    [
        ([], "bill-text-harvest"),
        (["--mode", "nightly"], "bill-text-harvest"),
        (["--mode=history"], "bill-text-history"),
        (["--mode", "history", "--biennium", "2025-26"], "bill-text-history"),
    ],
)
def test_each_mode_has_its_own_ledger_line(monkeypatch, argv, slug) -> None:
    """``/health/jobs`` shows a slug's latest run: history's would hide a failed nightly."""
    seen = []
    monkeypatch.setattr(harvest_module, "run_job", lambda name, *a, **k: seen.append(name) or 0)
    harvest_module.main(argv)
    assert seen == [slug]


def test_the_cli_refuses_a_label_that_is_no_biennium() -> None:
    with pytest.raises(SystemExit) as exit_:
        harvest_module.main(["--mode", "history", "--biennium", "2020-21"])
    assert exit_.value.code == 2


async def test_the_nightly_takes_no_other_biennium(roots, server, job) -> None:
    """The way round the quiet period, closed."""
    result = await job.run(biennium=["2019-20"])
    assert result.outcome == "failed"
    assert server.requests == []


def test_a_summary_is_json(roots) -> None:
    summary = harvest_module.TextHarvestSummary(mode=MODE_NIGHTLY, max_requests=1)
    summary.bienniums[OPEN] = harvest_module.BienniumCounts()
    json.dumps(JobResult.ok(summary).counters)
