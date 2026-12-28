"""The committee-meetings backfill one-shot (#797): 1999-00 → 2021-22, in two steps.

    python -m usa_wa_adapter_legislature.meetings.raw_backfill --fetch-to DIR
    python -m usa_wa_adapter_legislature.meetings.raw_backfill --land-from DIR

WSL answers ``GetCommitteeMeetings`` back to 1999-00 (#64's probe, which archived nothing) and
we hold it from 2023. This asks for the twelve bienniums between, one request each, as calendar
windows (:func:`~.windows.calendar_window`): the last then covers December 2022, which 2021-22's
filing window (#597) would leave missing.

**Fetch, then land.** The nightly builds whatever the live store holds, and an older window can
register committees nobody has reviewed, permanently. So the fetch lands only in a scratch store
(the live root is refused) for a scratch build, and ``--land-from`` later copies the same bytes
into the live one with the fetch's own time, asking WSL nothing. It lands every window or none.

**The budget is the owner's** (:data:`REQUEST_BUDGET`, 2026-12-27), counted from the manifests,
so a rerun can't reset it and a failed request spends it too. The run stops at its first
failure: an outage costs one request, not the rest. An answer the parser rejects is still kept
in the scratch store, named by its sha256, so finding out why costs no other. A window either
store holds is never asked for again. The client binds to the vendored WSDL (#563), so WSL sees
the counted requests and no WSDL load.

**Never beside another WSL job.** #649's nightly guard is asked before every request, and the
shared backfill lock is taken in the *live* store wherever the fetch lands, because that is
where the daily legislation backfill (#28) holds it.

Outcome: ``ok`` when complete or paused; ``degraded`` when a window failed, came back with no
meetings, or is past the budget; ``failed`` when the run is refused before it starts.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawStore, get_raw_root, record_fetch
from clearinghouse_domain_legislative.terms import biennium_start_year, bienniums_in_range
from usa_wa_adapter_legislature.committee_actions.raw_backfill import (
    DEFAULT_MARGIN_MINUTES,
    LOCK_NAME,
    biennium_label,
    exclusive_lock,
    pipeline_conflict,
)
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.meetings.windows import calendar_window, meetings_resource_id
from usa_wa_adapter_legislature.transport import WSL_BASE_URL, WSLClient, vendored_wsdl

logger = get_logger(__name__)

JOB_SLUG = "wsl-meetings-backfill"

#: The first biennium WSL answers with meetings (#64: 1997-98 and earlier are empty).
MEETINGS_FLOOR = "1999-00"

#: The last biennium the archive lacks: ``2023-01-01:2024-12-31`` is held.
MEETINGS_LAST = "2021-22"

#: Requests the owner approved (#797, 2026-12-27): one per window. More goes back to the owner.
REQUEST_BUDGET = 12

#: Between requests. Each answer is about 1.4 MB, the largest WSL serves us.
DEFAULT_PAUSE_SECONDS = 10.0

_SERVICE = "CommitteeMeetingService"
_URL = f"{WSL_BASE_URL}/{_SERVICE}.asmx#GetCommitteeMeetings"

Window = tuple[datetime, datetime]


def backfill_windows(first: str, last: str) -> list[Window]:
    """The calendar window of each biennium ``first`` → ``last``, oldest first."""
    return [calendar_window(biennium) for biennium in bienniums_in_range(first, last)]


def _ids(windows: Iterable[Window]) -> list[str]:
    return [meetings_resource_id(begin, end) for begin, end in windows]


def _requests_spent(stores: Iterable[RawStore], resource_ids: list[str]) -> int:
    """How many requests these windows have cost so far, failures included. A landed answer
    keeps its fetch time, so the same one in both stores counts once."""
    wanted = set(resource_ids)
    return len(
        {
            (entry["resource_id"], entry["fetched_at"])
            for store in stores
            for path in store.manifest_paths()
            for entry in store.read_manifest(path)["entries"]
            if entry["resource_id"] in wanted
        }
    )


async def _ask(client: Any, begin: datetime, end: datetime) -> Any:
    fetched = await client.fetch_committee_meetings(begin, end)
    if not fetched.wire:
        raise ValueError("WSL answered with no bytes")
    return fetched


async def fetch_windows(
    scratch: RawStore,
    live: RawStore,
    client: Any,
    windows: list[Window],
    *,
    guard: Callable[[], str | None] | None,
    budget: int = REQUEST_BUDGET,
    pause: float = DEFAULT_PAUSE_SECONDS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, Any]:
    """Ask WSL for each window neither store holds, into ``scratch``; stop at the first
    failure, the guard's word, or ``budget``. Each answer closes its own manifest.

    ``requests`` is what these windows have cost over every run, ``over_budget`` the ones left
    unasked, ``empty`` the ones that answered with no meetings (kept, for a person to read),
    ``rejected`` the sha256 of an answer that did not parse: an object no manifest names."""
    ids = _ids(windows)
    held = scratch.latest().keys() | live.latest().keys()
    counters: dict[str, Any] = {
        "held": sum(resource_id in held for resource_id in ids),
        "fetched": 0,
        "unchanged": 0,
        "skipped_fresh": 0,
        "errors": 0,
        "requests": _requests_spent((scratch, live), ids),
        "empty": [],
        "over_budget": [],
        "rejected": None,
        "paused": None,
    }
    wanted = [
        (resource_id, window)
        for resource_id, window in zip(ids, windows, strict=True)
        if resource_id not in held
    ]
    asked = 0
    for resource_id, (begin, end) in wanted:
        if counters["requests"] >= budget:
            counters["over_budget"].append(resource_id)
            continue
        if asked:
            await sleep(pause)
        if guard and (reason := guard()):
            counters["paused"] = reason
            break
        run = scratch.open_run()
        outcome = await record_fetch(
            run,
            scratch,
            resource_id,
            _URL,
            lambda b=begin, e=end: _ask(client, b, e),
            counters,
            0,
            log_event="wsl_meetings_backfill_fetch_failed",
        )
        run.close()
        asked += 1
        counters["requests"] += 1
        if outcome.error:
            if client.last_wire:
                counters["rejected"], _ = scratch.put_object(client.last_wire)
            break
        meetings = len(outcome.payload.records)
        if not meetings:
            counters["empty"].append(resource_id)
        logger.info(
            "wsl_meetings_backfill_window",
            extra={
                "resource_id": resource_id,
                "meetings": meetings,
                "bytes": len(outcome.payload.wire),
            },
        )
    counters["complete"] = set(ids) <= scratch.latest().keys() | live.latest().keys()
    return counters


def _held_entry(store: RawStore, resource_id: str) -> dict[str, Any]:
    """The manifest entry behind ``store``'s newest ok fetch of ``resource_id``."""
    newest = store.latest()[resource_id]
    manifest = store.read_manifest(store.runs_dir / f"{newest['run_id']}.json")
    return next(
        entry
        for entry in manifest["entries"]
        if entry["resource_id"] == resource_id and entry["sha256"] == newest["sha256"]
    )


def land_windows(scratch: RawStore, live: RawStore, windows: list[Window]) -> dict[str, int]:
    """Copy each window ``live`` lacks out of ``scratch``, in one run, with no request: the same
    bytes under the same id, ``url`` and ``fetched_at``.

    ``ValueError``, with nothing visible in ``live``, when a window is in neither store or a
    scratch object's bytes don't match its sha256."""
    ids = _ids(windows)
    held, fetched = live.latest(), scratch.latest()
    wanted = [resource_id for resource_id in ids if resource_id not in held]
    if missing := [resource_id for resource_id in wanted if resource_id not in fetched]:
        raise ValueError(f"not fetched yet: {', '.join(missing)}")
    run = live.open_run()
    for resource_id in wanted:
        entry = _held_entry(scratch, resource_id)
        body = scratch.read_object(entry["sha256"])
        if hashlib.sha256(body).hexdigest() != entry["sha256"]:
            raise ValueError(f"{resource_id}: the scratch object's bytes do not match its sha256")
        run.record(
            resource_id,
            body,
            url=entry["url"],
            content_type=entry["content_type"],
            fetched_at=datetime.strptime(entry["fetched_at"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(
                tzinfo=UTC
            ),
        )
    if wanted:
        run.close()
    return {"landed": len(wanted), "held": len(ids) - len(wanted)}


def _client() -> WSLClient:
    return WSLClient(_SERVICE, wsdl=vendored_wsdl(_SERVICE))


def _refusal(scratch_dir: Path, live: RawStore) -> str | None:
    """Why a run can't start on these two stores, or ``None``."""
    if not live.latest():
        return f"no live raw store under {live.root}: set USA_WA_RAW_ROOT or --root"
    if scratch_dir.resolve().is_relative_to(live.root.resolve()):
        return "the scratch store is in the live one, which the next nightly publishes from"
    return None


async def _backfill_job(ctx: JobContext) -> JobResult:
    args = ctx.args
    live = RawStore(Path(args.root) if args.root else get_raw_root(), WSL_SOURCE_SLUG)
    scratch_dir = Path(args.fetch_to or args.land_from)
    if refused := _refusal(scratch_dir, live):
        return JobResult.failed({"refused": refused})
    scratch = RawStore(scratch_dir, WSL_SOURCE_SLUG)
    windows = backfill_windows(args.first, args.last)
    margin = timedelta(minutes=args.margin_minutes)

    def guard() -> str | None:
        if args.no_nightly_guard:
            return None
        return pipeline_conflict(datetime.now(UTC), margin=margin)

    with exclusive_lock(live.source_dir / LOCK_NAME) as free:
        if not free:
            return JobResult.failed({"refused": "another backfill holds the lock"})
        if args.land_from:
            # A nightly mid-build must not see its archive change under it.
            if reason := guard():
                return JobResult.ok({"paused": reason})
            try:
                return JobResult.ok(land_windows(scratch, live, windows))
            except ValueError as exc:
                return JobResult.failed({"refused": str(exc)})
        counters = await fetch_windows(
            scratch,
            live,
            _client(),
            windows,
            guard=guard,
            budget=args.budget,
            pause=args.pause_seconds,
        )
    if counters["errors"] or counters["empty"] or counters["over_budget"]:
        return JobResult.degraded(counters)
    return JobResult.ok(counters)


def _backfill_biennium(value: str) -> str:
    """``--first``/``--last``: a biennium WSL has meetings for and the archive lacks."""
    label = biennium_label(value)
    floor, last = biennium_start_year(MEETINGS_FLOOR), biennium_start_year(MEETINGS_LAST)
    if not floor <= biennium_start_year(label) <= last:
        raise argparse.ArgumentTypeError(
            f"{value!r} is outside the backfill, {MEETINGS_FLOOR} to {MEETINGS_LAST}"
        )
    return label


def _add_args(parser: argparse.ArgumentParser) -> None:
    step = parser.add_mutually_exclusive_group(required=True)
    step.add_argument("--fetch-to", metavar="DIR", help="Ask WSL, into this scratch raw store.")
    step.add_argument(
        "--land-from", metavar="DIR", help="Copy a scratch store's windows into the live one."
    )
    parser.add_argument("--root", default=None, help="The live raw store (USA_WA_RAW_ROOT).")
    parser.add_argument(
        "--first",
        type=_backfill_biennium,
        default=MEETINGS_FLOOR,
        help=f"First biennium (default the floor, {MEETINGS_FLOOR}).",
    )
    parser.add_argument(
        "--last",
        type=_backfill_biennium,
        default=MEETINGS_LAST,
        help=f"Last biennium, inclusive (default {MEETINGS_LAST}).",
    )
    parser.add_argument(
        "--budget",
        type=int,
        default=REQUEST_BUDGET,
        help="Requests these windows may cost over every run. The owner's to raise.",
    )
    parser.add_argument("--pause-seconds", type=float, default=DEFAULT_PAUSE_SECONDS)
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
    """Backfill ``GetCommitteeMeetings`` into a scratch raw store, or land one."""
    return run_job(
        JOB_SLUG,
        _backfill_job,
        argv=argv,
        prog="python -m usa_wa_adapter_legislature.meetings.raw_backfill",
        description="Backfill WSL committee meetings, 1999-00 to 2021-22 (#797).",
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
