"""The amendment harvest's passes (#719): the nightly's one year and one list, and the
operator's one-shot document history."""

import logging
from datetime import UTC, date, datetime

import pytest
from amendment_fakes import FakeWSL, amendment

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.amendments.adoption import ADOPTIONS
from usa_wa_adapter_legislature.amendments.passes import (
    amendment_year,
    documents_history,
    harvest_nightly,
)
from usa_wa_adapter_legislature.amendments.raw_harvest import job_outcome
from usa_wa_adapter_legislature.bill_text.harvest import LIST_NOT_OPEN, list_states
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG

LIST = "amendment-documents:2027-28"
BILLS = "bill-documents:2027-28"


@pytest.mark.parametrize(
    ("biennium", "today", "year"),
    [
        # December of an even year: the filing biennium is the next one, so its first year is
        # asked, and the closed year (recorded, adopted) never is again.
        ("2027-28", date(2026, 12, 18), 2027),
        ("2027-28", date(2027, 1, 4), 2027),
        ("2027-28", date(2028, 3, 1), 2028),
        ("2029-30", date(2028, 12, 7), 2029),
    ],
)
def test_the_nightly_asks_the_current_year_only(biennium, today, year) -> None:
    assert amendment_year(biennium, today) == year


async def test_a_night_lands_the_year_and_the_biennium_s_two_lists(tmp_path) -> None:
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    client = FakeWSL(
        years={2027: [amendment()]},
        documents={"2027-28": [{"Name": "x"}]},
        bills={"2027-28": [{"Name": "1000"}, {"Name": "1001"}]},
    )
    counters = await harvest_nightly(
        store, client, client, biennium="2027-28", today=date(2027, 2, 1)
    )
    assert client.calls == [
        ("GetAmendments", 2027),
        ("GetAllDocumentsByClass", "2027-28"),
        ("GetAllDocumentsByClass:Bills", "2027-28"),
    ]
    assert counters["year"] == 2027
    assert (counters["fetched"], counters["errors"]) == (3, 0)
    assert (counters["amendments"], counters["documents"]) == (1, 1)
    assert counters["bill_documents"] == 2
    assert {"amendments:2027", "amendment-documents:2027-28", "bill-documents:2027-28"} <= set(
        store.latest()
    )


async def test_an_empty_year_is_a_valid_night(tmp_path) -> None:
    """2027 before the session opens: 0 rows, landed, no error."""
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    counters = await harvest_nightly(
        store, FakeWSL(), FakeWSL(), biennium="2027-28", today=date(2026, 12, 18)
    )
    assert (counters["fetched"], counters["errors"], counters["amendments"]) == (3, 0, 0)
    assert "amendments:2027" in store.latest()


async def test_a_fault_is_contained_and_counted(tmp_path) -> None:
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    client = FakeWSL(faults={2027})
    counters = await harvest_nightly(
        store, client, client, biennium="2027-28", today=date(2027, 2, 1)
    )
    assert (counters["fetched"], counters["errors"]) == (2, 1)
    assert counters["amendments"] is None


async def test_a_night_says_whether_the_biennium_s_list_was_held_before_it(tmp_path) -> None:
    """The unpublished-biennium signature needs it: a list once landed can't be unpublished."""
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    client = FakeWSL(faults={"2027-28"}, bill_faults={"2027-28"})
    first = await harvest_nightly(
        store, client, client, biennium="2027-28", today=date(2026, 12, 18)
    )
    assert first["documents_held"] is False
    assert first["bill_documents_held"] is False
    client.faults.clear()
    client.bill_faults.clear()
    await harvest_nightly(store, client, client, biennium="2027-28", today=date(2026, 12, 19))
    client.faults.add("2027-28")
    third = await harvest_nightly(
        store, client, client, biennium="2027-28", today=date(2026, 12, 20)
    )
    assert third["documents_held"] is True
    assert third["bill_documents_held"] is True


def _hold(store: RawStore, *resource_ids: str) -> None:
    run = store.open_run()
    for resource_id in resource_ids:
        run.record(resource_id, b"[]", url="u")
    run.close()


async def _rollover_night(store: RawStore, client: FakeWSL) -> dict:
    """A night between the filing flip and the session: 2027-28 filed for, 2027 asked."""
    return await harvest_nightly(
        store, client, client, biennium="2027-28", today=date(2026, 12, 26)
    )


def _events(caplog, level: int) -> list[tuple[str, str]]:
    return [
        (r.message, getattr(r, "resource_id", None)) for r in caplog.records if r.levelno == level
    ]


UNPUBLISHED = "wsl_amendments_documents_unpublished"
FAILED = "wsl_amendments_fetch_failed"


async def test_bills_open_and_amendments_refused_is_a_quiet_night(tmp_path, caplog) -> None:
    """Every nightly since 2026-12-22 (#760): one WARNING, no ERROR, no traceback, no error."""
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    _hold(store, BILLS)
    client = FakeWSL(faults={"2027-28"}, bills={"2027-28": [{"Name": "1000"}]})
    counters = await _rollover_night(store, client)
    assert _events(caplog, logging.ERROR) == []
    assert _events(caplog, logging.WARNING) == [(UNPUBLISHED, LIST)]
    assert not any(r.exc_info for r in caplog.records)
    assert (counters["fetched"], counters["errors"]) == (2, 0)
    assert (counters["documents"], counters["bill_documents"]) == (None, 1)
    assert counters["documents_unpublished"] == "2027-28"
    assert counters["bill_documents_unpublished"] is None
    assert job_outcome(counters).outcome == "ok"
    assert len(client.calls) == 3  # one request each: the gate asks nothing twice


async def test_both_lists_refused_is_a_biennium_not_open_yet(tmp_path, caplog) -> None:
    """The rollover's first nights (#748): no bill prefiled, no list ever held."""
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    client = FakeWSL(faults={"2027-28"}, bill_faults={"2027-28"})
    counters = await _rollover_night(store, client)
    assert _events(caplog, logging.ERROR) == []
    assert _events(caplog, logging.WARNING) == [(UNPUBLISHED, LIST), (UNPUBLISHED, BILLS)]
    assert counters["errors"] == 0
    assert counters["documents_unpublished"] == "2027-28"
    assert counters["bill_documents_unpublished"] == "2027-28"
    assert job_outcome(counters).outcome == "ok"


async def test_a_refused_list_is_still_recorded_as_asked(tmp_path) -> None:
    """The text harvest (#748) tells a list WSL refused (``not-open``) from one the pipeline
    never asked for (``missing``, a fault) by the ``err`` entry."""
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    since = datetime.now(UTC).replace(microsecond=0)
    await _rollover_night(store, FakeWSL(faults={"2027-28"}, bill_faults={"2027-28"}))
    assert list_states(store, [LIST, BILLS], since=since) == {
        LIST: LIST_NOT_OPEN,
        BILLS: LIST_NOT_OPEN,
    }
    assert not {LIST, BILLS} & set(store.latest())


@pytest.mark.parametrize(
    ("client", "held", "failed"),
    [
        pytest.param(
            FakeWSL(years={2027: [amendment()]}, faults={"2027-28"}), (), [LIST], id="year-has-rows"
        ),
        pytest.param(FakeWSL(faults={2027, "2027-28"}), (), ["amendments:2027", LIST], id="year"),
        pytest.param(FakeWSL(faults={"2027-28"}), (LIST,), [LIST], id="list-held"),
        pytest.param(
            FakeWSL(faults={"2027-28"}, unreachable={"GetAllDocumentsByClass"}),
            (),
            [LIST],
            id="not-a-fault",
        ),
        pytest.param(
            FakeWSL(years={2027: [amendment()]}, faults={"2027-28"}, bill_faults={"2027-28"}),
            (),
            [LIST, BILLS],
            id="both-lists-year-has-rows",
        ),
        pytest.param(FakeWSL(bill_faults={"2027-28"}), (), [BILLS], id="bills-alone"),
        pytest.param(
            FakeWSL(faults={"2027-28"}, bill_faults={"2027-28"}), (BILLS,), [BILLS], id="bills-held"
        ),
        pytest.param(
            FakeWSL(
                faults={"2027-28"},
                bill_faults={"2027-28"},
                unreachable={"GetAllDocumentsByClass:Bills"},
            ),
            (),
            [BILLS],
            id="bills-not-a-fault",
        ),
        pytest.param(
            FakeWSL(
                faults={"2027-28"},
                bill_faults={"2027-28"},
                unreachable={"GetAllDocumentsByClass"},
            ),
            (),
            [LIST, BILLS],
            id="bills-beside-a-list-that-was-not-refused",
        ),
    ],
)
async def test_any_other_lost_list_is_an_outage(tmp_path, caplog, client, held, failed) -> None:
    """Each list is gated on its own condition: what misses it is logged at ERROR with its
    traceback, counted, and degrades the job, as before #760."""
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    if held:
        _hold(store, *held)
    counters = await _rollover_night(store, client)
    assert _events(caplog, logging.ERROR) == [(FAILED, rid) for rid in failed]
    assert all(r.exc_info for r in caplog.records if r.levelno == logging.ERROR)
    assert counters["errors"] == len(failed)
    assert job_outcome(counters).outcome == "degraded"


async def test_an_adopted_year_is_never_asked_again(tmp_path) -> None:
    """``USA_WA_BIENNIUM`` pinned to a closed biennium: its adopted year stays closed."""
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    client = FakeWSL()
    counters = await harvest_nightly(
        store, client, client, biennium="2025-26", today=date(2026, 3, 1)
    )
    assert client.calls == []
    assert counters["closed"] == 3


def test_the_adopted_targets_are_what_the_nightly_treats_as_closed() -> None:
    assert ("amendments:2026", "amendment-documents:2025-26") == (
        ADOPTIONS[23][2],
        ADOPTIONS[26][2],
    )


async def test_the_history_asks_each_missing_biennium_once(tmp_path) -> None:
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    run = store.open_run()
    run.record("amendment-documents:2005-06", b"[]", url="u")
    run.close()
    client = FakeWSL()
    counters = await documents_history(store, client, last="2009-10")
    assert client.calls == [
        ("GetAllDocumentsByClass", "2003-04"),
        ("GetAllDocumentsByClass", "2007-08"),
        ("GetAllDocumentsByClass", "2009-10"),
    ]
    assert (counters["fetched"], counters["landed_before"]) == (3, 1)
    client.calls.clear()
    await documents_history(store, client, last="2009-10")
    assert client.calls == []


async def test_the_history_never_asks_an_adopted_list(tmp_path) -> None:
    """The run that adopts a list must not ask it: adoption is buffered until the run closes,
    so the store's index can't say it is held (the live run of 2026-12-19 re-asked 2025-26)."""
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    client = FakeWSL()
    counters = await documents_history(store, client, last="2025-26")
    assert ("GetAllDocumentsByClass", "2025-26") not in client.calls
    assert len(client.calls) == 11
    assert counters["closed"] == 1
