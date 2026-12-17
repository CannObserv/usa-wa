"""The legislation backfill (#28): every closed biennium from the floor, newest first.

    python -m usa_wa_adapter_legislature.legislation.raw_backfill \\
        [--first 1991-92] [--last 2025-26] [--budget-minutes 55] [--root PATH] \\
        [--no-nightly-guard] [--no-harvest-guard]

Walks ``--last`` → ``--first`` (D7, owner 12-16: newest first; defaults the last biennium
before the filing one → :data:`~.passes.LEGISLATION_FLOOR`), landing each biennium's by-year
lists, monthly status windows, ``GetLegislation`` records and settled sponsors
(:func:`~.passes.backfill_biennium`). **Resumable** as #649's is: a resource the store holds is
never asked again, and manifests close every :data:`~..committee_actions.passes.CHUNK` records.

Before any request it adopts #641's held recordings (:mod:`.adoption`) — no WSL call, so it
runs even when a guard holds the run. Then it asks nothing until:

- **tonight's harvest has landed** (:func:`harvest_gate`): the filing biennium's prefile or
  introduced-since list fetched today (UTC), so the backfill never runs ahead of the current
  biennium (owner, 12-14). ``--no-harvest-guard`` off-host only.
- **the nightly is clear** (#649's :func:`pipeline_conflict`, ``--margin-minutes``), asked
  again at every chunk edge and once a minute: the WSL limiter is per process.
- **the budget holds** (``--budget-minutes``; the timer passes 55 of its 60, D6).

One WSL backfill at a time: the lock (:data:`LOCK_NAME`) is #649's too.

Outcome: ``ok`` when complete or paused, ``degraded`` when a biennium ends with a failed fetch
(rerun to retry it), ``failed`` when another backfill holds the lock or ``--first`` is after
``--last``.
"""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawStore, get_raw_root
from clearinghouse_domain_legislative.terms import biennium_start_year, bienniums_in_range
from usa_wa_adapter_legislature.committee_actions.passes import CHUNK, Paused, RunRoller
from usa_wa_adapter_legislature.committee_actions.raw_backfill import (
    DEFAULT_MARGIN_MINUTES,
    LOCK_NAME,
    biennium_label,
    default_last,
    exclusive_lock,
    pipeline_conflict,
)
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.legislation.adoption import adopt_held, adoptable
from usa_wa_adapter_legislature.legislation.passes import (
    LEGISLATION_FLOOR,
    Parsers,
    backfill_biennium,
    nightly_landed,
)
from usa_wa_adapter_legislature.transport import WSLClient
from usa_wa_common.legislative_calendar import SITE_TZ, harvest_biennium

logger = get_logger(__name__)

JOB_SLUG = "wsl-legislation-backfill"

_KINDS = ("lists", "status", "records", "sponsors")


def _site_today() -> date:
    return datetime.now(SITE_TZ).date()


def newest_first(first: str, last: str) -> list[str]:
    """``last`` down to ``first`` (D7)."""
    return list(reversed(bienniums_in_range(first, last)))


def budget_guard(
    minutes: float, *, clock: Callable[[], float] = time.monotonic
) -> Callable[[], str | None]:
    """A guard that objects once ``minutes`` have passed since it was made."""
    deadline = clock() + minutes * 60

    def guard() -> str | None:
        return f"the {minutes:g}-minute budget is spent" if clock() >= deadline else None

    return guard


def harvest_gate(store: RawStore, filing: str, now: datetime) -> str | None:
    """Why the backfill must wait: tonight's ``filing`` legislation harvest has not landed."""
    if nightly_landed(store.latest(), filing, now):
        return None
    return f"tonight's {filing} legislation harvest has not landed"


def _either(*guards: Callable[[], str | None] | None) -> Callable[[], str | None] | None:
    active = [guard for guard in guards if guard is not None]
    if not active:
        return None

    def guard() -> str | None:
        return next((reason for g in active if (reason := g())), None)

    return guard


def _adopt(store: RawStore) -> int:
    """Adopt what #641 recorded, in a run of its own; opens none when there is nothing to."""
    landed = store.latest()
    if not adoptable(landed):
        return 0
    run = store.open_run()
    try:
        return len(adopt_held(run, landed))
    finally:
        run.close()


async def run_backfill(
    store: RawStore,
    client: Any,
    bienniums: list[str],
    *,
    guard: Callable[[], str | None] | None,
    gate: Callable[[], str | None] | None,
    every: int = CHUNK,
    parsers: Parsers = Parsers(),
) -> dict[str, Any]:
    """Adopt, then backfill ``bienniums`` in order. ``gate`` is asked once, before the first
    request; ``guard`` then and at every chunk edge. ``calls`` counts requests made."""
    started = time.monotonic()
    counters: dict[str, Any] = {
        "adopted": _adopt(store),
        "bienniums": [],
        "paused": None,
        "complete": False,
    }
    reason = (gate() if gate else None) or (guard() if guard else None)
    if reason:
        counters["paused"] = reason
    else:
        roller = RunRoller(store, every=every, guard=guard)
        try:
            for biennium in bienniums:
                done = await backfill_biennium(store, roller, client, biennium, parsers=parsers)
                counters["bienniums"].append(done)
                logger.info("wsl_legislation_backfill_biennium", extra={"counters": done})
        except Paused as paused:
            counters["paused"] = str(paused)
            if paused.counters is not None:
                counters["bienniums"].append(paused.counters)
        finally:
            roller.close()
    passes = counters["bienniums"]
    counters["calls"] = sum(
        # ``unchanged`` is a subset of ``fetched`` (a wire the store already held, #304).
        p[kind][key]
        for p in passes
        for kind in _KINDS
        for key in ("fetched", "errors")
    )
    counters["seconds"] = round(time.monotonic() - started, 1)
    counters["complete"] = (
        counters["paused"] is None
        and len(passes) == len(bienniums)
        and all(p["complete"] for p in passes)
    )
    return counters


async def _backfill_job(ctx: JobContext) -> JobResult:
    args = ctx.args
    root = Path(args.root) if args.root else get_raw_root()
    store = RawStore(root, WSL_SOURCE_SLUG)
    store.source_dir.mkdir(parents=True, exist_ok=True)
    today = _site_today()
    last = args.last or default_last(today)
    if biennium_start_year(args.first) > biennium_start_year(last):
        return JobResult.failed({"refused": f"--first {args.first} is after --last {last}"})
    with exclusive_lock(store.source_dir / LOCK_NAME) as free:
        if not free:
            return JobResult.failed({"refused": "another WSL backfill holds the lock"})
        margin = timedelta(minutes=args.margin_minutes)
        nightly = (
            None
            if args.no_nightly_guard
            else lambda: pipeline_conflict(datetime.now(UTC), margin=margin)
        )
        budget = budget_guard(args.budget_minutes) if args.budget_minutes else None
        filing = harvest_biennium(today)
        gate = (
            None
            if args.no_harvest_guard
            else lambda: harvest_gate(store, filing, datetime.now(UTC))
        )
        counters = await run_backfill(
            store,
            WSLClient("LegislationService"),
            newest_first(args.first, last),
            guard=_either(budget, nightly),
            gate=gate,
            every=CHUNK,
        )
    if counters["complete"] or counters["paused"]:
        return JobResult.ok(counters)
    return JobResult.degraded(counters)


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")
    parser.add_argument(
        "--first",
        type=biennium_label,
        default=LEGISLATION_FLOOR,
        help=f"Oldest biennium, the walk's end (default the floor, {LEGISLATION_FLOOR}).",
    )
    parser.add_argument(
        "--last",
        type=biennium_label,
        default=None,
        help="Newest biennium, the walk's start (default the one before the filing biennium).",
    )
    parser.add_argument(
        "--budget-minutes",
        type=float,
        default=None,
        help="Stop, resumable, once this many minutes have passed (default no budget).",
    )
    parser.add_argument(
        "--margin-minutes",
        type=float,
        default=DEFAULT_MARGIN_MINUTES,
        help="Stop when the nightly is due within this many minutes.",
    )
    parser.add_argument(
        "--no-nightly-guard",
        action="store_true",
        help="Skip the systemd check: only on a host without usa-wa-pipeline's units.",
    )
    parser.add_argument(
        "--no-harvest-guard",
        action="store_true",
        help="Start without tonight's legislation harvest: only on a host without the nightly.",
    )


def main(argv: list[str] | None = None) -> int:
    """Backfill WSL legislation into the raw store."""
    return run_job(
        JOB_SLUG,
        _backfill_job,
        argv=argv,
        prog="python -m usa_wa_adapter_legislature.legislation.raw_backfill",
        description="Backfill WSL legislation into the raw store, newest first (#28).",
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
