"""``CommitteeActionService`` passes (#649): reported-out lists → per-bill executive actions.

**The bill list** is each rostered committee's ``GetLegislationReportedOutOfCommittee``. Measured
2026-12-03 (#649) by asking ``GetCommitteeExecutiveActionsByBill`` about every bill
``GetLegislationByYear`` lists: in 2003-04, 1,737 of 4,730 bills have an action and all 1,737 are
on one of the 37 committees' lists (2,354 bills); in 2001-02, 28 of 4,654, all listed. WSL
requires a committee and an agency and refuses a window that crosses its biennium edge, so the
lists are per committee, and the committees are the ``committees-roster:<biennium>`` wire the WSL
harvest already landed, parsed offline (no request).

**Two passes share it.** The backfill (:func:`backfill_biennium`) reads each biennium's whole
window and skips any resource already landed, so a rerun resumes; :class:`RunRoller` closes a
manifest every few hundred records, so a crash loses one chunk at most, and checks a guard at
each chunk edge. The nightly (:func:`harvest_window`) reads a few trailing days of the filing
biennium and asks again for every bill its lists name, so a bill's later actions land on its one
resource.

Each list wire and each per-bill wire lands under its own resource id
(:mod:`usa_wa_adapter_legislature.resources`); every request passes the central WSL limiter
inside the transport. Nothing here parses for staging: that is #650.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from time import monotonic
from typing import Any

from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawRun, RawStore, record_fetch
from usa_wa_adapter_legislature.parsing import (
    parse_committees,
    parse_legislation_reported_out_of_committee,
)
from usa_wa_adapter_legislature.resources import (
    COMMITTEES_ROSTER_RESOURCE_PREFIX,
    committee_exec_actions_resource_id,
    committee_reported_resource_id,
)
from usa_wa_adapter_legislature.transport import WSL_BASE_URL
from usa_wa_common.legislative_calendar import filing_biennium_on, term_start

logger = get_logger(__name__)

#: The first biennium whose executive actions carry officer titles, confirmed over two whole
#: bienniums (#649, 2026-12-03): 2003-04's 2,203 actions carry 18,953 signers, 7,073 titled,
#: Jan 2003 → Mar 2004; 2001-02's 36 actions (28 bills, 2001 only) carry 12 signers, none titled.
CAS_FLOOR = "2003-04"

#: The nightly window's trailing days before today (#649). Today alone would lose a night's
#: actions to one missed run; three cover a missed night or two. Its cost, replayed over
#: 2025-02-17 → 02-21 (#649, 2026-12-03): 132 → 320 calls a night, 66 → 160 s added, peaking on
#: the policy cutoff; the re-asks (225 of that night's 286 bills, unchanged) are the price.
WINDOW_DAYS = 3

#: Records per manifest in the backfill: about two minutes of paced calls.
CHUNK = 250

#: The backfill's guard is also asked once this many seconds have passed since it was last
#: asked (#649 CR 9): a chunk is two minutes only at WSL's usual pace, and each call may take
#: up to the transport's per-read bound (#669, 30 s), so a slow WSL could stretch one chunk
#: past the guard's margin.
GUARD_SECONDS = 60.0

SERVICE_URL = f"{WSL_BASE_URL}/CommitteeActionService.asmx"


class Paused(Exception):
    """The backfill stopped at a chunk edge because its guard said so; nothing is lost.

    ``counters`` is the interrupted biennium's, as far as it got (#331)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.counters: dict[str, Any] | None = None


class RunRoller:
    """One backfill's manifests: a fresh :class:`RawRun` every ``every`` records.

    A run's entries reach the store only when it closes, so one run per backfill would lose
    hours to a crash; one per chunk loses a chunk. ``guard`` is asked at each chunk edge, after
    the close, and between edges once ``guard_seconds`` have passed on ``clock`` (#649 CR 9); a
    reason closes the open chunk and raises :class:`Paused`, and the next run resumes."""

    def __init__(
        self,
        store: RawStore,
        *,
        every: int = CHUNK,
        guard: Callable[[], str | None] | None = None,
        guard_seconds: float = GUARD_SECONDS,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.store = store
        self.every = every
        self.guard = guard
        self.guard_seconds = guard_seconds
        self._clock = clock
        self._asked = clock()
        self._run: RawRun | None = store.open_run()
        self._count = 0

    @property
    def run(self) -> RawRun:
        if self._run is None:
            raise RuntimeError("RunRoller is closed")
        return self._run

    def tick(self) -> None:
        """Count one recorded entry; at ``every``, close the chunk and consult the guard, and
        between edges consult it whenever ``guard_seconds`` have passed."""
        self._count += 1
        if self._count >= self.every:
            self._close()
            reason = self._ask(self._clock())
            if reason:
                raise Paused(reason)
            self._run = self.store.open_run()
        elif self.guard is not None:
            now = self._clock()
            if now - self._asked >= self.guard_seconds:
                reason = self._ask(now)
                if reason:
                    self._close()
                    raise Paused(reason)

    def close(self) -> None:
        """Close the open chunk, if it recorded anything, counted by :meth:`tick` or not."""
        self._close()

    def _ask(self, now: float) -> str | None:
        self._asked = now
        return self.guard() if self.guard else None

    def _close(self) -> None:
        if self._run is not None and self._run.recorded:
            self._run.close()
        self._run = None
        self._count = 0


def reported_window(biennium: str) -> tuple[date, date]:
    """The whole-biennium window WSL accepts for the reported-out lists: the term start (it
    refused 2003-01-01 and 2003-01-02 for 2003-04, and took 2003-01-13) through December 31 of
    the second year."""
    return term_start(biennium), date(int(biennium[:4]) + 1, 12, 31)


def nightly_window(today: date, *, days: int = WINDOW_DAYS) -> tuple[str, date, date] | None:
    """The nightly's ``(biennium, begin, end)``: ``days`` trailing days and today, in the
    filing biennium (#597) — the rule the WSL harvest targets by — clamped to its term start.

    ``None`` between the filing flip and the term start: the new biennium's committees have
    not met, and a window reaching back into the old one would cross WSL's biennium edge."""
    biennium = filing_biennium_on(today)
    start = term_start(biennium)
    if today < start:
        return None
    return biennium, max(start, today - timedelta(days=days)), today


def roster_committees(
    store: RawStore,
    biennium: str,
    counters: dict[str, Any],
    *,
    parse_roster: Callable[[bytes], list[dict]] = parse_committees,
) -> list[tuple[str, str, str]] | None:
    """The ``(id, agency, name)`` of each committee in the stored ``committees-roster`` wire,
    or ``None`` (``roster_missing``) when the store holds none. A committee without all three
    is skipped and counted (``committees_unkeyed``): the list call needs the name and agency."""
    entry = store.latest().get(f"{COMMITTEES_ROSTER_RESOURCE_PREFIX}{biennium}")
    path = store.object_path(entry["sha256"]) if entry and entry.get("sha256") else None
    if path is None or not path.is_file():
        counters["roster_missing"] = 1
        logger.warning("wsl_cas_roster_missing", extra={"biennium": biennium})
        return None
    keyed = []
    for committee in parse_roster(path.read_bytes()):
        committee_id, agency, name = (committee.get(k) for k in ("Id", "Agency", "Name"))
        if committee_id is None or not agency or not name:
            counters["committees_unkeyed"] += 1
            logger.warning("wsl_cas_committee_unkeyed", extra={"record": committee})
            continue
        keyed.append((str(committee_id), agency, name))
    counters["committees"] = len(keyed)
    return keyed


def _pass_counters(biennium: str) -> dict[str, Any]:
    def fetches() -> dict[str, int]:
        return {"fetched": 0, "unchanged": 0, "skipped_fresh": 0, "errors": 0, "landed_before": 0}

    return {
        "biennium": biennium,
        "roster_missing": 0,
        "committees": 0,
        "committees_unkeyed": 0,
        "bills": 0,
        "lists": fetches(),
        "actions": fetches(),
    }


def _bill_numbers(rows: list[dict]) -> set[int]:
    return {row["BillNumber"] for row in rows if row.get("BillNumber") is not None}


async def _land_lists(
    store: RawStore,
    run: Callable[[], RawRun],
    tick: Callable[[], None],
    client: Any,
    biennium: str,
    begin: date,
    end: date,
    committees: list[tuple[str, str, str]],
    counters: dict[str, Any],
    *,
    landed: dict[str, dict] | None,
    parse_reported: Callable[[bytes], list[dict]],
) -> set[int]:
    """Land each committee's reported-out list for ``[begin, end]``; return the bills named.

    With ``landed`` (the backfill), a list already in the store is read back, not asked for."""
    lists = counters["lists"]
    bills: set[int] = set()
    first, last = datetime.combine(begin, time.min), datetime.combine(end, time(23, 59, 59))
    for committee_id, agency, name in committees:
        rid = committee_reported_resource_id(biennium, begin, end, committee_id, agency, name)
        if landed is not None and rid in landed:
            lists["landed_before"] += 1
            bills |= _bill_numbers(
                parse_reported(store.object_path(landed[rid]["sha256"]).read_bytes())
            )
            continue
        outcome = await record_fetch(
            run(),
            store,
            rid,
            f"{SERVICE_URL}?committee={committee_id}&begin={begin}&end={end}"
            "#GetLegislationReportedOutOfCommittee",
            lambda n=name, a=agency: client.fetch_legislation_reported_out_of_committee(
                n, a, first, last
            ),
            lists,
            0.0,
            log_event="wsl_cas_fetch_failed",
        )
        tick()
        if outcome.payload is not None:
            bills |= _bill_numbers(outcome.payload.records)
    return bills


async def _land_actions(
    store: RawStore,
    run: Callable[[], RawRun],
    tick: Callable[[], None],
    client: Any,
    biennium: str,
    bills: set[int],
    counters: dict[str, Any],
    *,
    landed: dict[str, dict] | None,
) -> None:
    """Land each bill's executive actions; with ``landed``, skip the ones already stored."""
    actions = counters["actions"]
    for bill in sorted(bills):
        rid = committee_exec_actions_resource_id(biennium, bill)
        if landed is not None and rid in landed:
            actions["landed_before"] += 1
            continue
        await record_fetch(
            run(),
            store,
            rid,
            f"{SERVICE_URL}?biennium={biennium}&billNumber={bill}"
            "#GetCommitteeExecutiveActionsByBill",
            lambda b=bill: client.fetch_committee_executive_actions(biennium, b),
            actions,
            0.0,
            log_event="wsl_cas_fetch_failed",
        )
        tick()


async def backfill_biennium(
    store: RawStore,
    roller: RunRoller,
    client: Any,
    biennium: str,
    *,
    parse_roster: Callable[[bytes], list[dict]] = parse_committees,
    parse_reported: Callable[[bytes], list[dict]] = parse_legislation_reported_out_of_committee,
) -> dict[str, Any]:
    """Land ``biennium``'s whole-window lists and every listed bill's actions, skipping what
    an earlier run landed. ``complete`` is true when nothing is left to ask: no missing roster,
    no failed fetch. Raises :class:`Paused` from ``roller``'s guard."""
    counters = _pass_counters(biennium)
    counters["complete"] = False
    committees = roster_committees(store, biennium, counters, parse_roster=parse_roster)
    if committees is None:
        return counters
    landed = store.latest()
    begin, end = reported_window(biennium)
    try:
        bills = await _land_lists(
            store,
            lambda: roller.run,
            roller.tick,
            client,
            biennium,
            begin,
            end,
            committees,
            counters,
            landed=landed,
            parse_reported=parse_reported,
        )
        counters["bills"] = len(bills)
        await _land_actions(
            store, lambda: roller.run, roller.tick, client, biennium, bills, counters, landed=landed
        )
    except Paused as paused:
        paused.counters = counters
        raise
    counters["complete"] = not (counters["lists"]["errors"] or counters["actions"]["errors"])
    return counters


async def harvest_window(
    store: RawStore,
    client: Any,
    *,
    today: date,
    days: int = WINDOW_DAYS,
    parse_roster: Callable[[bytes], list[dict]] = parse_committees,
) -> dict[str, Any]:
    """The nightly pass: the filing biennium's trailing-days lists, and every bill they name
    asked again (:func:`nightly_window`). ``window`` is ``None`` when there is none."""
    window = nightly_window(today, days=days)
    if window is None:
        return {"biennium": filing_biennium_on(today), "window": None}
    biennium, begin, end = window
    counters = _pass_counters(biennium)
    counters["window"] = [begin.isoformat(), end.isoformat()]
    try:
        committees = roster_committees(store, biennium, counters, parse_roster=parse_roster)
        if committees is None:
            return counters
        run = store.open_run()
        try:
            bills = await _land_lists(
                store,
                lambda: run,
                lambda: None,
                client,
                biennium,
                begin,
                end,
                committees,
                counters,
                landed=None,
                parse_reported=parse_legislation_reported_out_of_committee,
            )
            counters["bills"] = len(bills)
            await _land_actions(
                store, lambda: run, lambda: None, client, biennium, bills, counters, landed=None
            )
        finally:
            run.close()
    except Exception:
        # Contained, counters intact (#331): the WSL harvest's own wires already landed.
        logger.exception("wsl_cas_window_failed", extra={"biennium": biennium})
        counters["failed"] = 1
    return counters


def window_degraded(counters: dict[str, Any] | None) -> bool:
    """The nightly pass lost something: a failed fetch, a missing roster, or a crash
    (``failed``). No window, and a quiet one, are not losses."""
    if not counters or counters.get("window") is None:
        return False
    return bool(
        counters.get("failed")
        or counters.get("roster_missing")
        or counters["lists"]["errors"]
        or counters["actions"]["errors"]
    )
