"""The agenda history backfill (#67): what every closed biennium's meetings had on their agendas.

    python -m usa_wa_adapter_legislature.meetings.agenda_backfill [--budget-minutes N]

One ``GetCommitteeMeetingItems`` for each meeting held from 1999-00 on: 26,137 calls over 14
bienniums, at most 2,423 in one (20 minutes). The owner's pace (2026-12-28): **one biennium a
night, working backwards**, so a run finishes the newest biennium with an unanswered agenda and
stops there. The filing biennium is the hourly capture's (:mod:`.agenda_capture`).

**Each agenda once.** A closed meeting's agenda no longer changes, so an answer the store holds is
never asked for again, and a rerun after a pause, a crash or a failure asks only for the rest.
The agendas come from every meetings wire ever archived, not the newest alone: a meeting WSL has
stopped listing stays in the public record (owner, 2026-12-26), so its agenda is asked for too.

**Where it ends.** A meeting listed in 1999 doesn't mean its items are. A biennium in which every
agenda answered empty ends the walk (``no_items_from``), rather than spend some 2,000 calls on
each older one to learn the same.

**Never beside another WSL job:** as the capture, it waits for the nightly and the shared backfill
lock, then holds the lock; at every chunk edge, and once a minute, it stops for the nightly or
its budget (``paused``, resumable).

Outcome: ``ok`` when the biennium is done or paused; ``degraded`` when an ask failed (the next run
retries it first), or on ``no_items_from``, which a person should check before the timer goes: a
night of wrongly empty answers looks the same. Once a run reports ``complete=true``, disable the
timer.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawStore, get_raw_root
from usa_wa_adapter_legislature.committee_actions.passes import CHUNK, Paused, RunRoller
from usa_wa_adapter_legislature.committee_actions.raw_backfill import (
    DEFAULT_MARGIN_MINUTES,
    LOCK_NAME,
    exclusive_lock,
    pipeline_conflict,
)
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.legislation.raw_backfill import budget_guard
from usa_wa_adapter_legislature.meetings.agendas import (
    STOP_AFTER,
    adopt_agenda,
    ask_agenda,
    meetings_client,
    wait_until_clear,
    wsl_busy,
)
from usa_wa_adapter_legislature.meetings.windows import (
    COMMITTEE_MEETINGS_RESOURCE_PREFIX,
    parse_meetings_resource_id,
)
from usa_wa_adapter_legislature.parsing import parse_committee_meetings, parse_meeting_agenda_ids
from usa_wa_adapter_legislature.resources import meeting_items_resource_id
from usa_wa_common.legislative_calendar import SITE_TZ, filing_biennium_on

logger = get_logger(__name__)

JOB_SLUG = "wsl-agenda-backfill"

#: Twice the busiest biennium's 20 minutes, for a night WSL is slow.
DEFAULT_BUDGET_MINUTES = 40.0
#: A capture run takes about two minutes; a slow one is waited for rather than failed on.
DEFAULT_WAIT_MINUTES = 15.0

#: What an answer with at least one item holds.
_ITEM = b"<CommitteeMeetingItem>"

Parser = Callable[[bytes], list[dict[str, Any]]]


def held_agendas(
    store: RawStore,
    *,
    parse: Parser = parse_committee_meetings,
    scan: Callable[[bytes], frozenset[int]] = parse_meeting_agenda_ids,
) -> dict[str, list[int]]:
    """Every agenda any archived ``committee-meetings:`` wire lists, by the filing biennium of
    its meeting's day, as ``committee_meetings`` files it. The newest listing gives the day."""
    wires: dict[str, tuple[str, str]] = {}
    for path in store.manifest_paths():
        for entry in store.read_manifest(path)["entries"]:
            if entry["status"] == "ok" and entry["resource_id"].startswith(
                COMMITTEE_MEETINGS_RESOURCE_PREFIX
            ):
                seen = (entry["fetched_at"], entry["resource_id"])
                wires[entry["sha256"]] = max(seen, wires.get(entry["sha256"], seen))
    filed: dict[int, str] = {}
    for sha256, (_, resource_id) in sorted(wires.items(), key=lambda w: w[1], reverse=True):
        body = store.read_object(sha256)
        # A scan costs a fraction of a parse, and most nightly copies add no meeting.
        if scan(body) <= filed.keys():
            continue
        opens = parse_meetings_resource_id(resource_id)[0]
        for meeting in parse(body):
            at = meeting.get("Date")
            day = opens if at is None or at.year == 1 else at
            filed.setdefault(int(meeting["AgendaId"]), filing_biennium_on(day.date()))
    agendas: dict[str, list[int]] = {}
    for agenda_id in sorted(filed):
        agendas.setdefault(filed[agenda_id], []).append(agenda_id)
    return dict(sorted(agendas.items()))


def _empty(store: RawStore, latest: dict[str, dict], agendas: list[int]) -> int:
    """How many of ``agendas`` answered with no items. Empty answers are byte-identical, so
    each distinct object is read once."""
    has_items: dict[str, bool] = {}
    empty = 0
    for agenda_id in agendas:
        sha256 = latest[meeting_items_resource_id(agenda_id)]["sha256"]
        if sha256 not in has_items:
            has_items[sha256] = _ITEM in store.read_object(sha256)
        empty += not has_items[sha256]
    return empty


def _missing(latest: dict[str, dict], agendas: list[int]) -> list[int]:
    return [i for i in agendas if meeting_items_resource_id(i) not in latest]


def _next(
    store: RawStore, agendas: dict[str, list[int]], today: date
) -> tuple[str | None, str | None]:
    """``(the newest closed biennium with an unanswered agenda, the biennium that ended the
    walk)``: one of them, or neither when every biennium is answered."""
    latest = store.latest()
    filing = filing_biennium_on(today)
    for biennium in sorted((b for b in agendas if b < filing), reverse=True):
        if _missing(latest, agendas[biennium]):
            return biennium, None
        if _empty(store, latest, agendas[biennium]) == len(agendas[biennium]):
            return None, biennium
    return None, None


async def backfill(
    store: RawStore,
    client: Any,
    *,
    today: date,
    guard: Callable[[], str | None] | None,
    every: int = CHUNK,
    parse_meetings: Parser = parse_committee_meetings,
    scan_ids: Callable[[bytes], frozenset[int]] = parse_meeting_agenda_ids,
) -> dict[str, Any]:
    """Answer one biennium's agendas, oldest id first. ``left`` counts those still unanswered,
    ``empty`` the ones that answered with no items, ``complete`` whether any biennium remains."""
    agendas = held_agendas(store, parse=parse_meetings, scan=scan_ids)
    biennium, no_items_from = _next(store, agendas, today)
    counters: dict[str, Any] = {
        "biennium": biennium,
        "agendas": 0,
        "adopted": 0,
        "asked": 0,
        "errors": 0,
        "empty": 0,
        "left": 0,
        "stopped": False,
        "paused": guard() if guard and biennium else None,
        "no_items_from": no_items_from,
        "complete": biennium is None,
    }
    if biennium is None:
        return counters
    wanted = agendas[biennium]
    counters["agendas"] = len(wanted)
    if not counters["paused"]:
        await _answer(store, client, _missing(store.latest(), wanted), counters, guard, every)
    latest = store.latest()
    unanswered = _missing(latest, wanted)
    counters["left"] = len(unanswered)
    counters["empty"] = _empty(store, latest, [i for i in wanted if i not in set(unanswered)])
    if not unanswered:
        following, counters["no_items_from"] = _next(store, agendas, today)
        counters["complete"] = following is None
    logger.info("wsl_agenda_backfill_biennium", extra={"counters": counters})
    return counters


async def _answer(
    store: RawStore,
    client: Any,
    agendas: list[int],
    counters: dict[str, Any],
    guard: Callable[[], str | None] | None,
    every: int,
) -> None:
    """Adopt or ask for each of ``agendas`` until done, paused, or failing in a row."""
    latest = store.latest()
    roller = RunRoller(store, every=every, guard=guard)
    in_a_row = 0
    try:
        for agenda_id in agendas:
            if in_a_row >= STOP_AFTER:
                counters["stopped"] = True
                break
            if adopt_agenda(roller.run, latest, agenda_id):
                counters["adopted"] += 1
            else:
                counters["asked"] += 1
                kept = await ask_agenda(roller.run, store, client, agenda_id, held=None)
                in_a_row = in_a_row + 1 if kept == "failed" else 0
                counters["errors"] += kept == "failed"
            roller.tick()
    except Paused as paused:
        counters["paused"] = str(paused)
    finally:
        roller.close()


async def _backfill_job(ctx: JobContext) -> JobResult:
    args = ctx.args
    store = RawStore(Path(args.root) if args.root else get_raw_root(), WSL_SOURCE_SLUG)
    if not store.latest():
        refused = f"no live raw store under {store.root}: set USA_WA_RAW_ROOT or --root"
        return JobResult.failed({"refused": refused})
    lock = store.source_dir / LOCK_NAME
    margin = None if args.no_nightly_guard else timedelta(minutes=args.margin_minutes)
    paused = await wait_until_clear(lambda: wsl_busy(lock, margin), limit=args.wait_minutes * 60)
    if paused is not None:
        return JobResult.ok({"paused": paused, "complete": False})
    budget = budget_guard(args.budget_minutes)

    def guard() -> str | None:
        reason = budget()
        if reason or margin is None:
            return reason
        return pipeline_conflict(datetime.now(UTC), margin=margin)

    with exclusive_lock(lock) as free:
        if not free:
            return JobResult.ok({"paused": "another WSL job took the lock", "complete": False})
        counters = await backfill(
            store, meetings_client(), today=datetime.now(SITE_TZ).date(), guard=guard
        )
    if counters["errors"] or counters["no_items_from"]:
        return JobResult.degraded(counters)
    return JobResult.ok(counters)


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")
    parser.add_argument(
        "--budget-minutes",
        type=float,
        default=DEFAULT_BUDGET_MINUTES,
        help="Stop, resumable, once this many minutes have passed.",
    )
    parser.add_argument(
        "--wait-minutes",
        type=float,
        default=DEFAULT_WAIT_MINUTES,
        help="How long to wait for another WSL job to finish.",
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
    """Backfill one closed biennium of committee-meeting agendas into the raw store."""
    return run_job(
        JOB_SLUG,
        _backfill_job,
        argv=argv,
        prog="python -m usa_wa_adapter_legislature.meetings.agenda_backfill",
        description="Backfill committee-meeting agendas, one biennium a run, newest first (#67).",
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
