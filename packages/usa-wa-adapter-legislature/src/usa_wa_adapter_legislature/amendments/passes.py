"""The amendment harvest's passes (#719): the nightly, with #748's bill document list, and the
operator's document history.

**The nightly** (:func:`harvest_nightly`) adopts held recordings (:mod:`.adoption`), then asks
these through the paced transport: ``GetAmendments`` for the harvest biennium's current
year (:func:`amendment_year`; owner, 12-18: the current year only), and the biennium's amendment
document list, whose ``Type`` is the chamber a committee amendment's wire lacks (E1). It asks one
thing more for #748: the biennium's **bill** document list, which with the amendment list names
every text file and when it last changed, the text harvest's plan. A year
that answers 0 rows is a valid night: 2027 before its session opens. A closed resource, one an
adoption stands for, is never asked.

**A list WSL hasn't opened yet is not an outage** (#760). In the rollover window
``GetAllDocumentsByClass`` answers the next biennium with a SOAP fault, so each list is asked
through a gate (:func:`_not_open_yet`) that reads the fault's type and the night's counters, never
its text. A gated list is counted (``documents_unpublished`` / ``bill_documents_unpublished``) and
logged once at WARNING; any other failure is an error, logged with its traceback.
``documents_held`` and ``bill_documents_held`` say whether the lists were held before the night.

**The history** (:func:`documents_history`) is the operator's one-shot: each biennium's document
list from :data:`DOCUMENTS_FLOOR` up to ``last`` that the store does not hold, a closed one never
(11 calls; the live run of 2026-12-19 made 12, re-asking the adopted 2025-26 list, answered
byte-identical, before ``CLOSED`` was checked here). It never runs in the nightly, so no
historical request is made in session.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

from zeep.exceptions import Fault

from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawRun, RawStore, record_fetch
from clearinghouse_domain_legislative.terms import (
    biennium_for_date,
    bienniums_in_range,
    parse_biennium,
)
from usa_wa_adapter_legislature.amendments.adoption import CLOSED, adopt_held
from usa_wa_adapter_legislature.attempts import attempt, replay
from usa_wa_adapter_legislature.coverage import AMENDMENTS_COVERAGE
from usa_wa_adapter_legislature.resources import (
    amendment_documents_resource_id,
    amendments_resource_id,
    bill_documents_resource_id,
)
from usa_wa_adapter_legislature.transport import WSL_BASE_URL

logger = get_logger(__name__)

#: ``GetAmendments`` answers from 2003; 2001–2002 are empty (#719 Q1).
AMENDMENTS_FLOOR = AMENDMENTS_COVERAGE.floor_year

#: The document history starts with the amendments' first biennium: the lists go back to
#: 1991-92 (#719 Q7), but before 2003 there is no amendment row for a chamber to complete.
DOCUMENTS_FLOOR = biennium_for_date(date(AMENDMENTS_FLOOR, 1, 1))

AMENDMENTS_URL = f"{WSL_BASE_URL}/AmendmentService.asmx"
DOCUMENTS_URL = f"{WSL_BASE_URL}/LegislativeDocumentService.asmx"


def amendment_year(biennium: str, today: date) -> int:
    """The year the nightly asks: ``today``'s when it falls in the harvest ``biennium``, else the
    biennium's first. In December of an even year the filing biennium is the next one, so its
    first year is asked and the closing year, recorded and adopted, is not asked again."""
    years = parse_biennium(biennium)
    return today.year if today.year in years else years[0]


def amendment_documents_url(biennium: str) -> str:
    """What an amendment document list's entry records as its request."""
    return f"{DOCUMENTS_URL}?biennium={biennium}&documentClass=Amendments#GetAllDocumentsByClass"


def bill_documents_url(biennium: str) -> str:
    """What a bill document list's entry records as its request."""
    return f"{DOCUMENTS_URL}?biennium={biennium}&documentClass=Bills#GetAllDocumentsByClass"


def _counters() -> dict[str, Any]:
    return {"fetched": 0, "unchanged": 0, "skipped_fresh": 0, "errors": 0, "landed_before": 0}


async def _land(
    run: RawRun,
    store: RawStore,
    resource_id: str,
    url: str,
    fetch: Callable[[], Any],
    counters: dict[str, Any],
) -> int | None:
    """Fetch and record ``resource_id``; its row count, or ``None`` on a contained failure."""
    outcome = await record_fetch(
        run, store, resource_id, url, fetch, counters, 0.0, log_event="wsl_amendments_fetch_failed"
    )
    return None if outcome.payload is None else len(outcome.payload.records)


def _not_open_yet(kind: str, failure: Exception | None, counters: dict[str, Any]) -> bool:
    """Whether the ``kind`` list failed as a biennium not yet open to
    ``LegislativeDocumentService`` makes it fail (live, 2026-12-18: the 2027-28 list faulted while
    ``GetAmendments(2027)`` answered 0 rows): a SOAP fault, the year answered with no rows, and
    the list never held. Once the year has an amendment or the list has landed, a fault is an
    outage.

    The ``Bills`` list opens first, with the first prefiled bill (#748: open on 2026-12-22, the
    ``Amendments`` list still refused), so its fault is "not yet" only on a night the amendment
    list, asked before it, was gated too."""
    return (
        isinstance(failure, Fault)
        and counters["amendments"] == 0
        and not counters[f"{kind}_held"]
        and (kind == "documents" or counters["documents_unpublished"] is not None)
    )


async def _land_list(
    kind: str,
    run: RawRun,
    store: RawStore,
    resource_id: str,
    url: str,
    fetch: Callable[[], Any],
    counters: dict[str, Any],
) -> int | None:
    """:func:`_land` for a document list, behind the :func:`_not_open_yet` gate.

    A gated ask still leaves its ``err`` entry: the text harvest (#748) tells a list WSL refused
    from one never asked for by it (``bill_text.harvest.list_states``)."""
    payload, failure = await attempt(fetch)
    if not _not_open_yet(kind, failure, counters):
        return await _land(run, store, resource_id, url, replay(payload, failure), counters)
    run.record(resource_id, None, url=url, status="err")
    counters[f"{kind}_unpublished"] = counters["biennium"]
    logger.warning(
        "wsl_amendments_documents_unpublished",
        extra={"resource_id": resource_id, "biennium": counters["biennium"], "issue": "#719"},
    )
    return None


async def harvest_nightly(
    store: RawStore,
    amendments: Any,
    documents: Any,
    *,
    biennium: str,
    today: date,
) -> dict[str, Any]:
    """The nightly over harvest ``biennium`` on Pacific day ``today``. A failed fetch is
    contained and counted (``errors``); the run's manifest is closed whatever happens."""
    year = amendment_year(biennium, today)
    landed = store.latest()
    counters = {
        **_counters(),
        "biennium": biennium,
        "year": year,
        "adopted": 0,
        "closed": 0,
        "amendments": None,
        "documents": None,
        "documents_held": amendment_documents_resource_id(biennium) in landed,
        "documents_unpublished": None,
        "bill_documents": None,
        "bill_documents_held": bill_documents_resource_id(biennium) in landed,
        "bill_documents_unpublished": None,
    }
    run = store.open_run()
    try:
        counters["adopted"] = len(adopt_held(run, store.latest()))
        # In this order: a list's gate reads what the asks before it answered.
        asks = (
            (
                "amendments",
                amendments_resource_id(year),
                f"{AMENDMENTS_URL}?year={year}#GetAmendments",
                lambda: amendments.fetch_amendments(year),
            ),
            (
                "documents",
                amendment_documents_resource_id(biennium),
                amendment_documents_url(biennium),
                lambda: documents.fetch_amendment_documents(biennium),
            ),
            (
                "bill_documents",
                bill_documents_resource_id(biennium),
                bill_documents_url(biennium),
                lambda: documents.fetch_bill_documents(biennium),
            ),
        )
        for kind, resource_id, url, fetch in asks:
            if resource_id in CLOSED:
                counters["closed"] += 1
            elif kind == "amendments":
                counters[kind] = await _land(run, store, resource_id, url, fetch, counters)
            else:
                counters[kind] = await _land_list(
                    kind, run, store, resource_id, url, fetch, counters
                )
    finally:
        run.close()
    return counters


async def documents_history(store: RawStore, documents: Any, *, last: str) -> dict[str, Any]:
    """Each amendment document list from :data:`DOCUMENTS_FLOOR` to ``last`` the store does not
    hold, adopted recordings first. Resumable: a held list is never asked again, and a closed one
    (an adoption's target) never at all, since this run's adoptions are not yet in the index."""
    counters = {**_counters(), "adopted": 0, "closed": 0, "bienniums": []}
    run = store.open_run()
    try:
        counters["adopted"] = len(adopt_held(run, store.latest()))
        landed = store.latest()
        for biennium in bienniums_in_range(DOCUMENTS_FLOOR, last):
            resource_id = amendment_documents_resource_id(biennium)
            if resource_id in CLOSED:
                counters["closed"] += 1
                continue
            if resource_id in landed:
                counters["landed_before"] += 1
                continue
            rows = await _land(
                run,
                store,
                resource_id,
                amendment_documents_url(biennium),
                lambda b=biennium: documents.fetch_amendment_documents(b),
                counters,
            )
            counters["bienniums"].append((biennium, rows))
    finally:
        run.close()
    return counters
