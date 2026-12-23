"""The ``CommitteeActionService`` backfill one-shot (#649): every closed biennium from the floor.

    python -m usa_wa_adapter_legislature.committee_actions.raw_backfill \\
        [--first 2003-04] [--last 2025-26] [--root PATH] [--no-nightly-guard]

Walks ``--first`` → ``--last`` (default: :data:`~.passes.CAS_FLOOR` → the last biennium
before the filing one), landing each biennium's reported-out lists and every listed bill's
executive actions (:func:`~.passes.backfill_biennium`). **Resumable:** a resource already in
the store is never asked for again, and manifests close every
:data:`~.passes.CHUNK` records, so a rerun after a crash, a pause or an error picks up where
the store stops. The flip side (#649 CR 6): a list, once landed, is never refreshed, so backfill
only bienniums whose committees have stopped reporting — the default ``--last`` does; an
explicit one is the operator's call (2025-26 before the 2026-12-07 flip, its sessions over).

**Never beside the nightly.** The WSL limiter is per process (``transport._WSL_LIMITER``), so
a backfill running with ``usa-wa-pipeline.service`` would double the request rate on WSL. Before
the first request, at every chunk edge, and once a minute between edges (a slow WSL stretches a
chunk; #649 CR 9) the guard (:func:`pipeline_conflict`) asks systemd whether the nightly is
running or due within ``--margin-minutes``; if so the run closes its chunk and stops ``ok`` with
``paused`` set. It fails closed: a schedule it cannot read is a reason to stop.
``--no-nightly-guard`` is for a host without the units. One backfill at a time: a second is
refused by an exclusive lock beside the store's ``latest.json``, shared with the legislation
backfill (#28). The guard watches only the
nightly (#649 CR 13): ``usa-wa-wsl-availability-probe`` (09:20Z daily until 2027-02-28) asks WSL
three questions from its own process, an overlap accepted — pausing for it would stop the
backfill every morning for a few seconds' calls.

Outcome: ``ok`` when complete or paused, ``degraded`` when a biennium ends with a missing
roster or a failed fetch (rerun to retry them), ``failed`` when another backfill holds the lock
or ``--first`` is after ``--last``.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import subprocess
import time
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawStore, get_raw_root
from clearinghouse_domain_legislative.terms import (
    biennium_start_year,
    bienniums_in_range,
    parse_biennium,
    previous_biennium,
)
from usa_wa_adapter_legislature.committee_actions.passes import (
    CAS_FLOOR,
    CHUNK,
    Paused,
    RunRoller,
    backfill_biennium,
)
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.parsing import (
    parse_committees,
    parse_legislation_reported_out_of_committee,
)
from usa_wa_adapter_legislature.transport import WSLClient
from usa_wa_common.legislative_calendar import SITE_TZ, filing_biennium_on

logger = get_logger(__name__)

JOB_SLUG = "wsl-cas-backfill"

#: Beside ``latest.json``; held for the whole run. Every WSL backfill's (#28 shares it): the
#: limiter is per process, so two backfills at once would double the rate on WSL.
LOCK_NAME = ".wsl-backfill.lock"

PIPELINE_SERVICE = "usa-wa-pipeline.service"
PIPELINE_TIMER = "usa-wa-pipeline.timer"

#: The nightly is running in any of these. Not ``systemctl is-active``: a ``Type=oneshot`` unit
#: is ``activating`` for its whole run, which ``is-active`` answers with exit 3 (#649 CR 1).
RUNNING_STATES = frozenset({"active", "activating", "reloading", "deactivating"})

#: How long before the nightly the guard stops: well over the guard's
#: :data:`~.passes.GUARD_SECONDS` between asks, plus one slow call.
DEFAULT_MARGIN_MINUTES = 20


def unit_state(
    service: str, *, run: Callable[..., subprocess.CompletedProcess] = subprocess.run
) -> str:
    """``service``'s systemd ``ActiveState``; one of :data:`RUNNING_STATES` while it runs."""
    return run(
        ["systemctl", "show", service, "-P", "ActiveState"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def pipeline_conflict(
    now: datetime,
    *,
    margin: timedelta,
    service: str = PIPELINE_SERVICE,
    timer: str = PIPELINE_TIMER,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> str | None:
    """Why the backfill must not ask WSL now, or ``None``: the nightly is running, or its timer
    elapses within ``margin``. Fails closed — a schedule it cannot read is a reason too.
    ``service`` and ``timer`` name another daily unit to keep clear of (#748's text harvest)."""
    try:
        state = unit_state(service, run=run)
        if state in RUNNING_STATES:
            return f"{service} is {state}"
        listed = run(
            ["systemctl", "list-timers", timer, "--all", "--output=json"],
            capture_output=True,
            text=True,
            check=False,
        )
        timers = json.loads(listed.stdout or "[]")
        next_us = next(t["next"] for t in timers if t.get("unit") == timer)
    except (
        OSError,
        ValueError,
        StopIteration,
        KeyError,
        TypeError,
        subprocess.CalledProcessError,
    ) as exc:
        return f"cannot read {timer}'s schedule ({type(exc).__name__})"
    due = datetime.fromtimestamp(next_us / 1_000_000, UTC)
    if due - now <= margin:
        return f"{timer} starts at {due:%H:%MZ}"
    return None


@contextlib.contextmanager
def exclusive_lock(path: Path) -> Iterator[bool]:
    """Hold ``path``'s exclusive ``flock`` for the block; yields whether it was free."""
    with open(path, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def biennium_label(value: str) -> str:
    """``--first``/``--last``: a ``YYYY-YY`` biennium, odd start, consecutive years. Refused at
    parse time (#649 CR 10) — a walk toward a label no biennium has never arrives."""
    try:
        start, end = parse_biennium(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    if start % 2 == 0 or end != start + 1:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a biennium (an odd year and the next, e.g. 2025-26)"
        )
    return value


def default_last(today: date) -> str:
    """The last biennium the nightly window no longer covers: the one before the filing
    biennium (#597). 2025-26 from the 2026-12-07 flip."""
    return previous_biennium(filing_biennium_on(today))


async def run_backfill(
    store: RawStore,
    client: Any,
    bienniums: list[str],
    *,
    guard: Callable[[], str | None] | None,
    every: int = CHUNK,
    parse_roster: Callable[[bytes], list[dict]] = parse_committees,
    parse_reported: Callable[[bytes], list[dict]] = parse_legislation_reported_out_of_committee,
) -> dict[str, Any]:
    """Backfill ``bienniums`` in order. ``calls`` counts the requests made (landed or failed),
    ``seconds`` the wall time; ``paused`` names the guard's reason when it stopped the run."""
    started = time.monotonic()
    counters: dict[str, Any] = {"bienniums": [], "paused": None, "complete": False}
    reason = guard() if guard else None
    if reason:
        counters["paused"] = reason
    else:
        roller = RunRoller(store, every=every, guard=guard)
        try:
            for biennium in bienniums:
                done = await backfill_biennium(
                    store,
                    roller,
                    client,
                    biennium,
                    parse_roster=parse_roster,
                    parse_reported=parse_reported,
                )
                counters["bienniums"].append(done)
                logger.info("wsl_cas_backfill_biennium", extra={"counters": done})
        except Paused as paused:
            counters["paused"] = str(paused)
            if paused.counters is not None:
                counters["bienniums"].append(paused.counters)
        finally:
            roller.close()
    passes = counters["bienniums"]
    counters["calls"] = sum(
        p[kind]["fetched"] + p[kind]["errors"] for p in passes for kind in ("lists", "actions")
    )
    counters["seconds"] = round(time.monotonic() - started, 1)
    counters["complete"] = (
        counters["paused"] is None
        and len(passes) == len(bienniums)
        and all(p["complete"] for p in passes)
    )
    return counters


async def _backfill_job(ctx: JobContext) -> JobResult:
    root = Path(ctx.args.root) if ctx.args.root else get_raw_root()
    store = RawStore(root, WSL_SOURCE_SLUG)
    store.source_dir.mkdir(parents=True, exist_ok=True)
    first = ctx.args.first
    last = ctx.args.last or default_last(datetime.now(SITE_TZ).date())
    if biennium_start_year(first) > biennium_start_year(last):
        # An operator's input, refused before the lock (#649 CR 17), not a traceback.
        return JobResult.failed({"refused": f"--first {first} is after --last {last}"})
    with exclusive_lock(store.source_dir / LOCK_NAME) as held:
        if not held:
            return JobResult.failed({"refused": "another backfill holds the lock"})
        margin = timedelta(minutes=ctx.args.margin_minutes)
        guard = (
            None
            if ctx.args.no_nightly_guard
            else lambda: pipeline_conflict(datetime.now(UTC), margin=margin)
        )
        counters = await run_backfill(
            store,
            WSLClient("CommitteeActionService"),
            bienniums_in_range(first, last),
            guard=guard,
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
        default=CAS_FLOOR,
        help=f"First biennium (default the floor, {CAS_FLOOR}).",
    )
    parser.add_argument(
        "--last",
        type=biennium_label,
        default=None,
        help="Last biennium, inclusive (default the one before the filing biennium).",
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


def main(argv: list[str] | None = None) -> int:
    """Backfill ``CommitteeActionService`` executive actions into the raw store."""
    return run_job(
        JOB_SLUG,
        _backfill_job,
        argv=argv,
        prog="python -m usa_wa_adapter_legislature.committee_actions.raw_backfill",
        description="Backfill WSL committee executive actions into the raw store (#649).",
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
