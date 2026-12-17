"""The ``LegislationService`` passes (#28): a closed biennium's backfill and the nightly.

**The backfill** (:func:`backfill_biennium`) lands one closed biennium, in the order #641's
recommendation gives: the two ``ByYear`` lists, the status history month by month (from
2001-02, the history's floor), ``GetLegislation`` for every number no held record covers, then each
sponsor-asked version's **settled** list (a closed biennium's only ask). It skips any resource
the store holds, so a rerun resumes and nothing is asked twice; an adopted #641 recording counts
as held (:mod:`.adoption`). Records come cheapest from a held bulk ``IntroducedSince`` wire —
2023-24 and 2025-26 — so only the numbers it lacks are asked one by one.

**The nightly** (:func:`harvest_nightly`) reads the filing biennium in bulk (#641 Q3): the type
list, the prefile list, each year's ``ByYear`` list once the year has begun, ``IntroducedSince``
from the filing window's first day, and the trailing week of status (on Sundays, the whole
biennium so far, month by month: the weekly reconcile). Numbers only ``ByYear`` lists (Senate
resolutions, some appointments) are asked one by one when new or when their status moved. Then
each version's sponsor list: once when first seen, and once settled
(:func:`~usa_wa_common.legislation.sponsors_settled_on`), under two ids (#28 C4). A per-night
cap defers the rest, so a heavy night cannot breach the pipeline unit's 1,800 s.

**Status is asked a month at a time.** #641's January windows (about 1 MB, the busiest month)
answered in 0.4–4 s; the whole 2025-26 range, 13× the bytes, took 82 s. The cost grows faster
than the window, and the transport bounds each read at 30 s (#669), so a whole-biennium call
risks timing out every night while WSL keeps working on it. A held window that covers a month —
an adopted January, or 2025-26's whole range — spares that month.

Every request passes the transport's WSL limiter. Nothing here parses for staging: rows are
read only to decide what to ask.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawRun, RawStore, record_fetch
from clearinghouse_domain_legislative.terms import biennium_start_year, parse_biennium
from usa_wa_adapter_legislature.committee_actions.passes import Paused, RunRoller
from usa_wa_adapter_legislature.coverage import (
    LEGISLATION_RECORD_COVERAGE,
    LEGISLATION_STATUS_COVERAGE,
)
from usa_wa_adapter_legislature.legislation.versions import (
    bill_numbers,
    sponsor_versions,
)
from usa_wa_adapter_legislature.parsing import (
    parse_legislation,
    parse_legislation_by_year,
    parse_legislation_introduced_since,
    parse_legislative_status_changes,
    parse_prefiled_legislation,
)
from usa_wa_adapter_legislature.resources import (
    LEGISLATION_SINCE_RESOURCE_PREFIX,
    LEGISLATION_STATUS_RESOURCE_PREFIX,
    bill_sponsors_resource_id,
    bill_sponsors_settled_resource_id,
    legislation_list_resource_id,
    legislation_prefiled_resource_id,
    legislation_resource_id,
    legislation_since_resource_id,
    legislation_status_resource_id,
    legislation_types_resource_id,
    parse_legislation_since_resource_id,
    parse_legislation_status_resource_id,
)
from usa_wa_adapter_legislature.transport import WSL_BASE_URL
from usa_wa_common.legislation import sponsors_settled_on
from usa_wa_common.legislative_calendar import filing_window

logger = get_logger(__name__)

#: ``GetLegislation`` and ``GetLegislationByYear`` answer from 1991-92; 1989-90 faults (#641 Q1).
LEGISLATION_FLOOR = LEGISLATION_RECORD_COVERAGE.range_start

#: Status history is complete from 2001-02 and empty, not a fault, before it (#641 Q5).
STATUS_FLOOR = LEGISLATION_STATUS_COVERAGE.range_start

#: The nightly's trailing status window, today included: a missed night or two is re-read.
NIGHTLY_STATUS_DAYS = 7

#: Sponsor asks a night at most, about 12.5 minutes at the 0.5 s courtesy rate: #641 Q3's
#: busiest day is 292 new versions, each asked twice. The rest wait for the next night. Pinned
#: to half the nightly unit's bound by scripts/tests/test_legislation_backfill_unit.py.
SPONSOR_ASKS_PER_NIGHT = 1500

SERVICE_URL = f"{WSL_BASE_URL}/LegislationService.asmx"

_SUNDAY = 6


@dataclass(frozen=True)
class Parsers:
    """The offline parses the passes read held wires with (the seam in :mod:`..parsing`)."""

    by_year: Callable[[bytes], list[dict]] = parse_legislation_by_year
    legislation: Callable[[bytes], list[dict]] = parse_legislation
    introduced_since: Callable[[bytes], list[dict]] = parse_legislation_introduced_since
    prefiled: Callable[[bytes], list[dict]] = parse_prefiled_legislation
    status: Callable[[bytes], list[dict]] = parse_legislative_status_changes


def status_range(biennium: str) -> tuple[date, date]:
    """A closed biennium's whole status window: its two calendar years. 2025-26's adopted
    recording asked exactly this, and the feed applies a window loosely anyway (#641 Q5)."""
    first, second = parse_biennium(biennium)
    return date(first, 1, 1), date(second, 12, 31)


def month_windows(begin: date, end: date) -> list[tuple[date, date]]:
    """``[begin, end]`` tiled by calendar month, the first and last clipped to the range."""
    windows = []
    start = begin
    while start <= end:
        following = date(start.year + start.month // 12, start.month % 12 + 1, 1)
        windows.append((start, min(end, following - timedelta(days=1))))
        start = following
    return windows


def _held_windows(landed: dict[str, dict], biennium: str) -> list[tuple[date, date]]:
    prefix = f"{LEGISLATION_STATUS_RESOURCE_PREFIX}{biennium}:"
    return [
        parse_legislation_status_resource_id(rid)[1:] for rid in landed if rid.startswith(prefix)
    ]


def since_date(biennium: str) -> date:
    """The filing biennium's ``IntroducedSince`` date: its filing window's first day.

    WSL stamps ``IntroducedDate`` at introduction — a prefiled bill carries the 0001-01-01
    sentinel until then (the 2026-12-16 recording), and 2025-26's earliest are the session's
    first day — so this misses nothing introduced, and a version introduced earlier still
    reaches the harvest through its ``ByYear`` list."""
    return filing_window(biennium)[0]


def nightly_landed(landed: dict[str, dict], biennium: str, now: datetime) -> bool:
    """Whether tonight's nightly has landed the filing biennium's bulk list: the prefile list or
    the ``IntroducedSince`` wire, fetched on ``now``'s UTC day. The backfill's start gate, so it
    never runs ahead of the current biennium (owner, 2026-12-14)."""
    today = now.astimezone(UTC).strftime("%Y-%m-%d")
    for resource_id in (
        legislation_prefiled_resource_id(biennium),
        legislation_since_resource_id(since_date(biennium)),
    ):
        entry = landed.get(resource_id)
        if entry is not None and entry["fetched_at"].startswith(today):
            return True
    return False


def _fetches() -> dict[str, int]:
    return {"fetched": 0, "unchanged": 0, "skipped_fresh": 0, "errors": 0, "landed_before": 0}


class _Lander:
    """One pass's landing: ``record_fetch`` into the current run, then ``tick``."""

    def __init__(
        self,
        store: RawStore,
        run: Callable[[], RawRun],
        tick: Callable[[], None],
        landed: dict[str, dict],
    ) -> None:
        self.store = store
        self.run = run
        self.tick = tick
        self.landed = landed

    def read(self, resource_id: str, parse: Callable[[bytes], list[dict]]) -> list[dict]:
        """The rows of a held wire."""
        return parse(self.store.object_path(self.landed[resource_id]["sha256"]).read_bytes())

    async def land(
        self,
        resource_id: str,
        query: str,
        fetch: Callable[[], Any],
        counters: dict[str, int],
    ) -> Any | None:
        """Fetch and record ``resource_id``; the payload, or ``None`` on a contained failure."""
        outcome = await record_fetch(
            self.run(),
            self.store,
            resource_id,
            f"{SERVICE_URL}?{query}",
            fetch,
            counters,
            0.0,
            log_event="wsl_legislation_fetch_failed",
        )
        self.tick()
        if outcome.payload is None:
            return None
        self.landed[resource_id] = {"sha256": None}  # held now: never asked again this pass
        return outcome.payload

    async def held_or_land(
        self,
        resource_id: str,
        query: str,
        fetch: Callable[[], Any],
        counters: dict[str, int],
        parse: Callable[[bytes], list[dict]],
    ) -> list[dict]:
        """A held wire's rows read back, or the wire fetched and its rows returned."""
        if resource_id in self.landed and self.landed[resource_id]["sha256"]:
            counters["landed_before"] += 1
            return self.read(resource_id, parse)
        payload = await self.land(resource_id, query, fetch, counters)
        return [] if payload is None else list(payload.records)


def _held_since_rows(lander: _Lander, biennium: str, parse: Callable) -> list[dict]:
    """Rows of every held ``IntroducedSince`` wire that can reach ``biennium``: one whose
    since-date is no later than the biennium's last day. Rows name their own biennium."""
    _, last = status_range(biennium)
    rows: list[dict] = []
    for resource_id in sorted(lander.landed):
        if not resource_id.startswith(LEGISLATION_SINCE_RESOURCE_PREFIX):
            continue
        if parse_legislation_since_resource_id(resource_id) <= last:
            rows.extend(lander.read(resource_id, parse))
    return rows


async def backfill_biennium(
    store: RawStore,
    roller: RunRoller,
    client: Any,
    biennium: str,
    *,
    parsers: Parsers = Parsers(),
) -> dict[str, Any]:
    """Land closed ``biennium``: lists, status range, records, settled sponsors, skipping
    what the store holds. ``complete`` when nothing failed. Raises :class:`Paused` from
    ``roller``'s guard, its ``counters`` as far as the pass got."""
    counters: dict[str, Any] = {
        "biennium": biennium,
        "lists": _fetches(),
        "status": _fetches(),
        "records": _fetches(),
        "sponsors": _fetches(),
        "numbers": 0,
        "versions": 0,
        "complete": False,
    }
    lander = _Lander(store, lambda: roller.run, roller.tick, store.latest())
    try:
        await _backfill(lander, client, biennium, parsers, counters)
    except Paused as paused:
        paused.counters = counters
        raise
    counters["complete"] = not any(
        counters[kind]["errors"] for kind in ("lists", "status", "records", "sponsors")
    )
    return counters


async def _backfill(
    lander: _Lander, client: Any, biennium: str, parsers: Parsers, counters: dict[str, Any]
) -> None:
    rows: list[dict] = []
    for year in parse_biennium(biennium):
        rows += await lander.held_or_land(
            legislation_list_resource_id(year),
            f"year={year}#GetLegislationByYear",
            lambda y=year: client.fetch_legislation_by_year(y),
            counters["lists"],
            parsers.by_year,
        )
    if biennium_start_year(biennium) >= biennium_start_year(STATUS_FLOOR):
        held = _held_windows(lander.landed, biennium)
        for begin, end in month_windows(*status_range(biennium)):
            if any(lo <= begin and end <= hi for lo, hi in held):
                counters["status"]["landed_before"] += 1
                continue
            await lander.land(
                legislation_status_resource_id(biennium, begin, end),
                f"biennium={biennium}&begin={begin}&end={end}#GetLegislativeStatusChanges",
                lambda b=begin, e=end: client.fetch_legislative_status_changes(biennium, b, e),
                counters["status"],
            )
    records = _held_since_rows(lander, biennium, parsers.introduced_since)
    covered = bill_numbers(records, biennium)
    numbers = bill_numbers(rows, biennium)
    counters["numbers"] = len(numbers)
    for number in sorted(numbers - covered):
        records += await lander.held_or_land(
            legislation_resource_id(biennium, number),
            f"biennium={biennium}&billNumber={number}#GetLegislation",
            lambda n=number: client.fetch_legislation(biennium, n),
            counters["records"],
            parsers.legislation,
        )
    versions = sponsor_versions([*rows, *records], biennium)
    counters["versions"] = len(versions)
    for bill_id in sorted(versions):
        resource_id = bill_sponsors_settled_resource_id(biennium, bill_id)
        if resource_id in lander.landed:
            counters["sponsors"]["landed_before"] += 1
            continue
        await lander.land(
            resource_id,
            f"biennium={biennium}&billId={bill_id}#GetSponsors",
            lambda b=bill_id: client.fetch_bill_sponsors(biennium, b),
            counters["sponsors"],
        )


def _nightly_counters(biennium: str) -> dict[str, Any]:
    return {
        "biennium": biennium,
        "fetched": 0,
        "unchanged": 0,
        "skipped_fresh": 0,
        "errors": 0,
        "landed_before": 0,
        "versions": 0,
        "list_only_numbers": 0,
        "sponsors_first": 0,
        "sponsors_settled": 0,
        "sponsors_deferred": 0,
    }


def _status_windows(biennium: str, today: date) -> list[tuple[date, date]]:
    """The trailing week, or on Sundays the whole biennium so far by month (the reconcile)."""
    if today.weekday() == _SUNDAY:
        return month_windows(since_date(biennium), today)
    return [(today - timedelta(days=NIGHTLY_STATUS_DAYS - 1), today)]


async def harvest_nightly(
    store: RawStore,
    client: Any,
    *,
    biennium: str,
    today: date,
    parsers: Parsers = Parsers(),
    sponsor_cap: int = SPONSOR_ASKS_PER_NIGHT,
) -> dict[str, Any]:
    """The nightly pass over filing ``biennium`` on Pacific day ``today``. A failed fetch is
    contained and counted (``errors``); the run's manifest is closed whatever happens."""
    counters = _nightly_counters(biennium)
    run = store.open_run()
    lander = _Lander(store, lambda: run, lambda: None, store.latest())
    try:
        await _nightly(lander, client, biennium, today, parsers, sponsor_cap, counters)
    finally:
        run.close()
    return counters


async def _fetch_rows(lander: _Lander, resource_id, query, fetch, counters) -> list[dict]:
    payload = await lander.land(resource_id, query, fetch, counters)
    return [] if payload is None else list(payload.records)


async def _nightly(
    lander: _Lander,
    client: Any,
    biennium: str,
    today: date,
    parsers: Parsers,
    sponsor_cap: int,
    counters: dict[str, Any],
) -> None:
    await lander.land(
        legislation_types_resource_id(biennium),
        "#GetLegislationTypes",
        client.fetch_legislation_types,
        counters,
    )
    bulk = await _fetch_rows(
        lander,
        legislation_prefiled_resource_id(biennium),
        "#GetPrefiledLegislation",
        client.fetch_prefiled_legislation,
        counters,
    )
    lists: list[dict] = []
    for year in parse_biennium(biennium):
        if year <= today.year:
            lists += await _fetch_rows(
                lander,
                legislation_list_resource_id(year),
                f"year={year}#GetLegislationByYear",
                lambda y=year: client.fetch_legislation_by_year(y),
                counters,
            )
    since = since_date(biennium)
    bulk += await _fetch_rows(
        lander,
        legislation_since_resource_id(since),
        f"sinceDate={since}#GetLegislationIntroducedSince",
        lambda: client.fetch_legislation_introduced_since(since),
        counters,
    )
    moved: list[dict] = []
    for begin, end in _status_windows(biennium, today):
        moved += await _fetch_rows(
            lander,
            legislation_status_resource_id(biennium, begin, end),
            f"biennium={biennium}&begin={begin}&end={end}#GetLegislativeStatusChanges",
            lambda b=begin, e=end: client.fetch_legislative_status_changes(biennium, b, e),
            counters,
        )
    records = await _list_only_records(
        lander, client, biennium, lists, bulk, moved, parsers, counters
    )
    await _sponsor_asks(
        lander, client, biennium, today, [*bulk, *lists, *records], sponsor_cap, counters
    )


async def _list_only_records(
    lander: _Lander,
    client: Any,
    biennium: str,
    lists: list[dict],
    bulk: list[dict],
    moved: list[dict],
    parsers: Parsers,
    counters: dict[str, Any],
) -> list[dict]:
    """Records of the numbers only ``ByYear`` lists: asked when new or when their status moved
    in the window, else read back from the store. A status row names its version, never its
    number, so the version rows map one to the other."""
    numbers = sorted(bill_numbers(lists, biennium) - bill_numbers(bulk, biennium))
    counters["list_only_numbers"] = len(numbers)
    number_of = {row["BillId"]: row["BillNumber"] for row in lists}
    active = {number_of.get(row.get("BillId")) for row in moved}
    records: list[dict] = []
    for number in numbers:
        resource_id = legislation_resource_id(biennium, number)
        if resource_id in lander.landed and number not in active:
            counters["landed_before"] += 1
            records += lander.read(resource_id, parsers.legislation)
            continue
        records += await _fetch_rows(
            lander,
            resource_id,
            f"biennium={biennium}&billNumber={number}#GetLegislation",
            lambda n=number: client.fetch_legislation(biennium, n),
            counters,
        )
    return records


async def _sponsor_asks(
    lander: _Lander,
    client: Any,
    biennium: str,
    today: date,
    rows: Iterable[dict],
    cap: int,
    counters: dict[str, Any],
) -> None:
    """Each version's first-seen ask, then its settled one when due; at most ``cap`` asks."""
    versions = sponsor_versions(rows, biennium)
    counters["versions"] = len(versions)
    asked = 0
    for bill_id in sorted(versions):
        first = bill_sponsors_resource_id(biennium, bill_id)
        settled = bill_sponsors_settled_resource_id(biennium, bill_id)
        if settled in lander.landed:
            continue
        settle_on = sponsors_settled_on(versions[bill_id])
        if settle_on is not None and today >= settle_on:
            resource_id, kind = settled, "sponsors_settled"
        elif first not in lander.landed:
            resource_id, kind = first, "sponsors_first"
        else:
            continue
        if asked >= cap:
            counters["sponsors_deferred"] += 1
            continue
        asked += 1
        payload = await lander.land(
            resource_id,
            f"biennium={biennium}&billId={bill_id}#GetSponsors",
            lambda b=bill_id: client.fetch_bill_sponsors(biennium, b),
            counters,
        )
        if payload is not None:
            counters[kind] += 1
