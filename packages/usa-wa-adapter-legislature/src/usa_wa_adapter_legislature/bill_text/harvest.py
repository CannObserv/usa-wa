"""The bill and amendment text harvest (#748): WSL's lists → the file server → ``text/``.

    python -m usa_wa_adapter_legislature.bill_text.harvest [--mode nightly|history]
        [--biennium YYYY-YY ...] [--max-requests N] [--budget-minutes M]
        [--root PATH] [--text-root PATH]

**One planner, two modes** (:mod:`.plan`): each reads a biennium's two document lists from the
raw store, compares them with what the text store holds, and asks the file server only for what
is new or changed.

- **nightly** (the default; ``usa-wa-bill-text.timer``, 08:45 UTC): the biennium being filed for.
  Its lists are the 08:00 pipeline's (:mod:`~usa_wa_adapter_legislature.amendments.raw_harvest`):
  this waits for a running pipeline to fetch them (:data:`LIST_WAIT`), then works from the lists
  it has. A list not fetched since that pipeline began is ``stale`` and degrades the run, since a
  stale list looks like a quiet night; one WSL has never answered and refused this morning is
  ``not-open``, and is no fault.
- **history** (``usa-wa-bill-text-history.timer``, 13:30 UTC): closed bienniums, newest first, a
  biennium finished before the next starts. A list never held is asked of WSL once, when its turn
  comes, under the WSL backfills' lock; the recorded ones are adopted instead. It guards itself in
  code, whatever its timer says: it refuses during :data:`QUIET_PERIODS` (the owner's: only the
  open biennium in session), and stops when the pipeline or the nightly harvest is running or due
  within :data:`GUARD_MARGIN`.

**Politeness.** The client and its one-a-second limiter are ``ocrfiles``', and so is the lock, so
one job at a time asks the host; a held lock is waited for (:data:`LOCK_WAIT`), then reported. No
run takes the UTC day past :data:`DAILY_CAP` requests, both modes and every retry counted, read
from the manifests; history leaves the nightly what it still needs of the day.
A run stops after a few failures in a row (:mod:`~usa_wa_adapter_legislature.text_capture`); a
document already known to fail doesn't count, so a few bad files can't hold up the rest.

**The change check sends the date and never the** ``ETag``, which this server changes from one
answer to the next for one unchanged file (audit, finding 8).

**Every request is recorded** with the list row that led to it, the date sent, the answer's
validators and the HTTP requests it took. A 200 with no ``Last-Modified``, or no bytes, is not a
file: ``err``, asked again. A 404 is ``absent``: the first degrades the run, the second settles
it. Before a second 404, or the fifth in a row, is believed, the server is asked for a file it is
known to hold in the same folder. If those are gone too, the 404 is the server's fault, not the
file's, and the run stops; if none is held there, the 404 takes a week to settle. Manifests close
every few entries, so a crash loses little.

Exit ``0``: done, paused at a cap, the budget or the guard, or history in a quiet period. Exit
``4`` (:data:`~clearinghouse_core.job.EXIT_DEGRADED`): a fetch or a list failed, a list was
stale, a listed file was found absent, the lock stayed held, or history could not start. Exit
``1``: bad arguments or a crash.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from pathlib import Path
from typing import Any

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import (
    RawStore,
    get_raw_root,
    record_fetch,
)
from clearinghouse_core.textstore import TextStore, get_text_root
from clearinghouse_domain_legislative.terms import bienniums_in_range
from usa_wa_adapter_legislature import parsing
from usa_wa_adapter_legislature.amendments.adoption import CLOSED, adopt_held, adoptable
from usa_wa_adapter_legislature.amendments.passes import (
    amendment_documents_url,
    bill_documents_url,
)
from usa_wa_adapter_legislature.bill_text.coverage import BILL_TEXT_SOURCE_SLUG
from usa_wa_adapter_legislature.bill_text.plan import (
    ATTEMPT_OK,
    LIST_FETCHED_AT_KEY,
    LISTED_DOCUMENT_KEY,
    LISTED_MODIFIED_KEY,
    MODE_KEY,
    REQUESTS_KEY,
    UNREADABLE_KEY,
    ListedDocument,
    TextState,
    is_failing,
    is_known_unreadable,
    is_lagging,
    is_settled_absent,
    plan,
)
from usa_wa_adapter_legislature.committee_actions.passes import Paused
from usa_wa_adapter_legislature.committee_actions.raw_backfill import (
    LOCK_NAME as WSL_BACKFILL_LOCK,
)
from usa_wa_adapter_legislature.committee_actions.raw_backfill import (
    PIPELINE_SERVICE,
    RUNNING_STATES,
    biennium_label,
    default_last,
    exclusive_lock,
    pipeline_conflict,
    unit_state,
)
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.ocrfiles.raw_harvest import lock_path
from usa_wa_adapter_legislature.ocrfiles.transport import (
    OcrFilesClient,
)
from usa_wa_adapter_legislature.resources import (
    amendment_documents_resource_id,
    bill_documents_resource_id,
)
from usa_wa_adapter_legislature.text_capture import CaptureCounts, FileCapture
from usa_wa_adapter_legislature.transport import WSLClient
from usa_wa_common.legislative_calendar import SITE_TZ, harvest_biennium

logger = get_logger(__name__)

#: Stable ledger identity (#178), the nightly's.
JOB_SLUG = "bill-text-harvest"
#: History's own: ``/health/jobs`` shows a slug's latest run, and history's would hide a failed
#: nightly every afternoon.
HISTORY_JOB_SLUG = "bill-text-history"

MODE_NIGHTLY = "nightly"
MODE_HISTORY = "history"

#: Requests a UTC day to the file server for preserved text, both modes together (owner,
#: 2026-12-22). The RCW and WAC harvest's cap is its own.
DAILY_CAP = 5000
#: Requests per run: the nightly's share, and for history whatever the day has left.
DEFAULT_MAX_REQUESTS = {MODE_NIGHTLY: 1000, MODE_HISTORY: DAILY_CAP}
#: Minutes per run. A thousand requests take about 18, five thousand about 87.
DEFAULT_BUDGET_MINUTES = {MODE_NIGHTLY: 25.0, MODE_HISTORY: 105.0}

#: The oldest biennium WSL lists documents for.
HISTORY_FLOOR = "1991-92"

#: Days history asks nothing, first and last included (owner, 2026-12-22): the 2027 session,
#: when only the open biennium is fetched.
QUIET_PERIODS: tuple[tuple[date, date], ...] = ((date(2027, 1, 11), date(2027, 4, 25)),)

#: How long before the pipeline or the nightly harvest history stops.
GUARD_MARGIN = timedelta(minutes=15)

NIGHTLY_SERVICE = "usa-wa-bill-text.service"
NIGHTLY_TIMER = "usa-wa-bill-text.timer"

#: When the pipeline's timer elapses (UTC): a list fetched since is this morning's.
PIPELINE_TIME = clock_time(8, 0)

#: How long the nightly waits for a running pipeline to fetch its lists: past the pipeline's own
#: TimeoutStartSec (30 minutes).
LIST_WAIT = timedelta(minutes=35)
#: How long it waits for a pipeline that hasn't started. After a reboot both timers catch up at
#: once, each after its own random delay of up to 5 minutes.
START_WAIT = timedelta(minutes=6)
#: How long either mode waits for the host's lock.
LOCK_WAIT = timedelta(minutes=10)
POLL_SECONDS = 30.0

#: Days on which an empty list is believed: every biennium listed has documents of its class, as
#: far as we know, so one empty answer is more likely an outage.
EMPTY_SETTLES = 2

LIST_FRESH = "fresh"
LIST_STALE = "stale"
LIST_NOT_OPEN = "not-open"
LIST_MISSING = "missing"
LIST_HELD = "held"
LIST_FETCHED = "fetched"
LIST_FAILED = "failed"
LIST_EMPTY = "empty"
_LIST_FAULTS = frozenset({LIST_STALE, LIST_MISSING, LIST_FAILED, LIST_EMPTY})

_sleep = asyncio.sleep


@dataclass(frozen=True)
class _DocumentClass:
    """One of WSL's document classes: how its list is named, asked for and read."""

    name: str
    resource_id: Callable[[str], str]
    url: Callable[[str], str]
    parse: Callable[[bytes], list[dict[str, Any]]]
    #: The :class:`WSLClient` method that fetches it.
    method: str


BILLS = _DocumentClass(
    "Bills",
    bill_documents_resource_id,
    bill_documents_url,
    parsing.parse_bill_documents,
    "fetch_bill_documents",
)
AMENDMENTS = _DocumentClass(
    "Amendments",
    amendment_documents_resource_id,
    amendment_documents_url,
    parsing.parse_amendment_documents,
    "fetch_amendment_documents",
)
DOCUMENT_CLASSES = (BILLS, AMENDMENTS)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def quiet_until(day: date) -> date | None:
    """The last day of the quiet period ``day`` falls in, or ``None``."""
    return next((last for first, last in QUIET_PERIODS if first <= day <= last), None)


def pipeline_began(now: datetime) -> datetime:
    """When the latest nightly pipeline was due to begin, as of ``now``."""
    today = datetime.combine(now.astimezone(UTC).date(), PIPELINE_TIME, UTC)
    return today if today <= now else today - timedelta(days=1)


@dataclass
class BienniumCounts(CaptureCounts):
    """One biennium's part of a run."""

    #: Each class's list: how this run came by it.
    lists: dict[str, str] = field(default_factory=dict)
    listed: int = 0
    #: Listed documents with a copy held, after the run.
    captured: int = 0
    #: Documents the server still serves older than the list says.
    lagging: int = 0
    #: Documents whose last fetch failed, this run or an earlier one.
    failing: int = 0
    absent_settled: int = 0
    #: List rows naming a file somewhere else.
    unreadable_rows: int = 0
    #: Those seen for the first time, the only ones that degrade the run.
    unreadable_new: int = 0
    #: Listed with no URL: nothing to ask for.
    no_url: int = 0
    #: Documents due that this run didn't get to.
    outstanding: int = 0

    @property
    def degraded(self) -> bool:
        """A failure the operator should hear about."""
        return bool(
            self.errors
            or self.absent
            or self.unreadable_new
            or _LIST_FAULTS.intersection(self.lists.values())
        )

    @property
    def complete(self) -> bool:
        """Nothing left to fetch. A lagging document has a copy, and is only watched."""
        return not (self.degraded or self.outstanding or self.failing)


@dataclass
class TextHarvestSummary:
    """One run, biennium by biennium in the order visited."""

    mode: str
    max_requests: int
    daily_cap: int = DAILY_CAP
    #: The day's requests before this run.
    daily_used: int = 0
    requests: int = 0
    paused: str | None = None
    #: Every biennium the run was given is finished: the sign to retire the history timer.
    complete: bool = False
    bienniums: dict[str, BienniumCounts] = field(default_factory=dict)

    @property
    def degraded(self) -> bool:
        """Any biennium's fault."""
        return any(counts.degraded for counts in self.bienniums.values())


class _Harvest(FileCapture[ListedDocument]):
    """One run over the file server, under the lock."""

    def __init__(
        self,
        raw: RawStore,
        text: TextStore,
        client: OcrFilesClient,
        *,
        summary: TextHarvestSummary,
        wsl: Any | None,
        **capture: Any,
    ) -> None:
        super().__init__(text, client, **capture)
        self.raw = raw
        self.summary = summary
        self.wsl = wsl

    def _extra(self, document: ListedDocument) -> dict[str, Any]:
        """What every entry says of the list row that led to it."""
        return {
            MODE_KEY: self.summary.mode,
            LISTED_MODIFIED_KEY: document.modified.isoformat() if document.modified else None,
            LISTED_DOCUMENT_KEY: document.row,
            LIST_FETCHED_AT_KEY: document.list_fetched_at,
        }

    # -- lists --------------------------------------------------------------------------------

    def _nightly_list(self, kind: _DocumentClass, biennium: str) -> str:
        """How this morning's pipeline left the list."""
        rid = kind.resource_id(biennium)
        return list_states(self.raw, [rid], since=pipeline_began(self.now()))[rid]

    async def _history_list(self, kind: _DocumentClass, biennium: str) -> str:
        """The list held, or asked of WSL once."""
        rid = kind.resource_id(biennium)
        held = self.raw.latest().get(rid)
        if held is not None and (rid in CLOSED or not self._is_doubtful(kind, rid, held)):
            return LIST_HELD
        self._check()
        self.raw.source_dir.mkdir(parents=True, exist_ok=True)
        with exclusive_lock(self.raw.source_dir / WSL_BACKFILL_LOCK) as free:
            if not free:
                raise Paused("another WSL backfill holds its lock")
            if self.wsl is None:
                self.wsl = WSLClient("LegislativeDocumentService")
            run = self.raw.open_run()
            try:
                outcome = await record_fetch(
                    run,
                    self.raw,
                    rid,
                    kind.url(biennium),
                    lambda: getattr(self.wsl, kind.method)(biennium),
                    {"fetched": 0, "unchanged": 0, "skipped_fresh": 0, "errors": 0},
                    0.0,
                    log_event="bill_text_list_failed",
                )
            finally:
                run.close()
        if outcome.error:
            return LIST_FAILED
        doubtful = self._is_doubtful(kind, rid, self.raw.latest()[rid])
        return LIST_EMPTY if doubtful else LIST_FETCHED

    def _is_doubtful(self, kind: _DocumentClass, rid: str, held: dict[str, Any]) -> bool:
        """Whether a held list is empty and WSL hasn't said so on another day too."""
        if kind.parse(self.raw.read_object(held["sha256"])):
            return False
        days = {
            entry["fetched_at"][:10]
            for path in self.raw.manifest_paths()
            for entry in self.raw.read_manifest(path)["entries"]
            if entry["resource_id"] == rid and entry["sha256"] == held["sha256"]
        }
        return len(days) < EMPTY_SETTLES

    def _documents(
        self, kind: _DocumentClass, biennium: str, counts: BienniumCounts
    ) -> list[ListedDocument]:
        """The held list's documents; a row naming a file elsewhere is recorded once and never
        asked for."""
        documents, unreadable = read_list(self.raw, kind, biennium)
        for document, url, detail in unreadable:
            counts.unreadable_rows += 1
            if is_known_unreadable(document, self.state.of(document)):
                continue
            counts.unreadable_new += 1
            logger.warning("bill_text_row_unreadable", extra={"detail": detail})
            extra = {**self._extra(document), UNREADABLE_KEY: True, "error": detail}
            self._record(document, None, "err", {**extra, REQUESTS_KEY: 0}, url=url)
            self.roller.tick()
        counts.no_url += sum(d.url is None for d in documents)
        return documents

    # -- a biennium ---------------------------------------------------------------------------

    async def biennium(self, biennium: str) -> None:
        """Ask for everything ``biennium``'s lists say is due."""
        counts = self.summary.bienniums.setdefault(biennium, BienniumCounts())
        history = self.summary.mode == MODE_HISTORY
        for kind in DOCUMENT_CLASSES:
            counts.lists[kind.name] = (
                await self._history_list(kind, biennium)
                if history
                else self._nightly_list(kind, biennium)
            )
        documents = [
            d for kind in DOCUMENT_CLASSES for d in self._documents(kind, biennium, counts)
        ]
        counts.listed = len(documents)
        asks = plan(
            documents,
            self.state.attempts,
            self.now(),
            up_days=self.state.up_days,
            missing=self.state.missing,
        )
        done = 0
        try:
            for ask in asks:
                if self.folder_is_missing(ask.document):
                    continue  # left outstanding
                self._check()
                done += 1
                await self._ask(ask, counts)
        finally:
            counts.outstanding = len(asks) - done
            for document in documents:
                tries = self.state.of(document)
                counts.captured += any(a.kind == ATTEMPT_OK for a in tries)
                counts.lagging += is_lagging(document, tries)
                counts.absent_settled += is_settled_absent(document, tries)
                counts.failing += is_failing(document, tries)
        if LIST_FAILED in counts.lists.values():
            # Its biennium isn't finished, and the next one's list would ask WSL again.
            raise Paused(f"WSL didn't answer a document list for {biennium}")

    # -- a document ---------------------------------------------------------------------------


def read_list(
    raw: RawStore, kind: _DocumentClass, biennium: str
) -> tuple[list[ListedDocument], list[tuple[ListedDocument, str, str]]]:
    """The held list's documents, and apart from them the rows whose URL isn't one of the file
    server's: each with that URL and what is wrong with it."""
    held = raw.latest().get(kind.resource_id(biennium))
    if held is None:
        return [], []
    documents, unreadable = [], []
    for row in kind.parse(raw.read_object(held["sha256"])):
        try:
            documents.append(ListedDocument.from_row(row, list_fetched_at=held["fetched_at"]))
        except ValueError as exc:
            document = ListedDocument.from_row(
                {**row, "HtmUrl": None}, list_fetched_at=held["fetched_at"]
            )
            document.row["HtmUrl"] = row["HtmUrl"]
            unreadable.append((document, row["HtmUrl"], str(exc)))
    return documents, unreadable


def _answers_since(raw: RawStore, since: datetime) -> dict[str, set[str]]:
    """The statuses recorded for each resource by the runs opened at or after ``since``."""
    stamp = since.strftime("%Y%m%dT%H%M%S")
    answers: dict[str, set[str]] = {}
    for path in raw.manifest_paths():
        if path.stem >= stamp:  # a run id begins with the second it opened
            for entry in raw.read_manifest(path)["entries"]:
                if datetime.fromisoformat(entry["fetched_at"]) >= since:
                    answers.setdefault(entry["resource_id"], set()).add(entry["status"])
    return answers


def list_states(raw: RawStore, rids: Sequence[str], *, since: datetime) -> dict[str, str]:
    """How the pipeline that began at ``since`` left each list: :data:`LIST_FRESH`,
    :data:`LIST_STALE` (held, but not fetched since), :data:`LIST_NOT_OPEN` (refused, and never
    held) or :data:`LIST_MISSING` (never held, and not asked)."""
    answers, landed = _answers_since(raw, since), raw.latest()
    states = {}
    for rid in rids:
        answered = answers.get(rid, set())
        if "ok" in answered or (rid in CLOSED and rid in landed):
            states[rid] = LIST_FRESH
        elif rid in landed:
            states[rid] = LIST_STALE
        else:
            states[rid] = LIST_NOT_OPEN if answered else LIST_MISSING
    return states


async def harvest_text(
    raw_root: Path | str,
    text_root: Path | str,
    *,
    mode: str,
    bienniums: Sequence[str],
    max_requests: int | None = None,
    budget_minutes: float | None = None,
    daily_cap: int = DAILY_CAP,
    reserve: Callable[[TextState], int] | None = None,
    guard: Callable[[], str | None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] = _utc_now,
    wsl: Any | None = None,
) -> TextHarvestSummary:
    """Bring ``bienniums`` up to date in order, until done or something pauses the run. The
    caller holds the host's lock. ``reserve`` says how many of the day's requests to leave
    alone."""
    raw = RawStore(raw_root, WSL_SOURCE_SLUG)
    text = TextStore(text_root, BILL_TEXT_SOURCE_SLUG)
    cap = DEFAULT_MAX_REQUESTS[mode] if max_requests is None else max_requests
    minutes = DEFAULT_BUDGET_MINUTES[mode] if budget_minutes is None else budget_minutes
    deadline = clock() + minutes * 60
    state = TextState.load(text)
    used = state.requests_on(now().astimezone(UTC).date().isoformat())
    summary = TextHarvestSummary(mode=mode, max_requests=cap, daily_cap=daily_cap, daily_used=used)
    kept = reserve(state) if reserve is not None else 0
    daily_left = max(daily_cap - used - kept, 0)
    if daily_left <= cap:
        limit, reason = daily_left, f"the {daily_cap}-request daily cap is spent"
        if kept:
            reason += f", but for {kept} kept for the nightly"
    else:
        limit, reason = cap, f"the {cap}-request cap is spent"
    async with OcrFilesClient(limit=limit) as client:
        run = _Harvest(
            raw,
            text,
            client,
            state=state,
            summary=summary,
            limit_reason=reason,
            over_budget=lambda: (
                f"the {minutes:g}-minute budget is spent" if clock() >= deadline else None
            ),
            guard=guard,
            clock=clock,
            now=now,
            wsl=wsl,
        )
        try:
            for biennium in dict.fromkeys(bienniums):
                await run.biennium(biennium)
            summary.complete = all(c.complete for c in summary.bienniums.values())
        except Paused as paused:
            summary.paused = str(paused)
        finally:
            run.roller.close()
            summary.requests = client.requests
    logger.info(
        "bill_text_harvest_complete",
        extra={
            "mode": mode,
            "requests": summary.requests,
            "daily_used": summary.daily_used,
            "paused": summary.paused,
            "complete": summary.complete,
            "outstanding": {b: c.outstanding for b, c in summary.bienniums.items()},
            "store": str(text.root),
        },
    )
    return summary


# --- the job ----------------------------------------------------------------------------------


def _pipeline_state() -> str:
    """The pipeline unit's state, or ``unknown`` on a host without it."""
    try:
        return unit_state(PIPELINE_SERVICE)
    except (OSError, ValueError) as exc:
        logger.warning("bill_text_pipeline_state_unreadable", extra={"detail": str(exc)})
        return "unknown"


async def _await_lists(raw: RawStore, biennium: str) -> None:
    """Wait while a pipeline that is running, or may be about to start, hasn't asked for
    ``biennium``'s lists yet."""
    rids = [kind.resource_id(biennium) for kind in DOCUMENT_CLASSES]
    began = pipeline_began(_utc_now())
    start_by, give_up = _utc_now() + START_WAIT, _utc_now() + LIST_WAIT
    ran = False
    while True:
        # The state first: a pipeline that ends between the two has already closed its lists.
        running = _pipeline_state() in RUNNING_STATES
        ran = ran or running
        if set(rids) <= set(_answers_since(raw, began)):
            return
        if not running and (ran or _utc_now() >= start_by):
            return
        if _utc_now() >= give_up:
            logger.warning("bill_text_lists_not_awaited", extra={"biennium": biennium})
            return
        await _sleep(POLL_SECONDS)


def _history_conflict() -> str | None:
    """Why history must not ask now: the pipeline or the nightly harvest is running or due."""
    at = _utc_now()
    return pipeline_conflict(at, margin=GUARD_MARGIN) or pipeline_conflict(
        at, margin=GUARD_MARGIN, service=NIGHTLY_SERVICE, timer=NIGHTLY_TIMER
    )


def nightly_reserve(raw: RawStore, state: TextState, now: datetime) -> int:
    """How many of the day's requests the nightly may still need: what its lists leave due, or
    its whole share when this morning's lists aren't in."""
    share = DEFAULT_MAX_REQUESTS[MODE_NIGHTLY]
    if pipeline_began(now).date() < now.astimezone(UTC).date():
        return share  # before 08:00: the day's nightly is still to come
    biennium = harvest_biennium(now.astimezone(SITE_TZ).date())
    rids = [kind.resource_id(biennium) for kind in DOCUMENT_CLASSES]
    if _LIST_FAULTS.intersection(list_states(raw, rids, since=pipeline_began(now)).values()):
        return share
    documents = [d for kind in DOCUMENT_CLASSES for d in read_list(raw, kind, biennium)[0]]
    due = plan(documents, state.attempts, now, up_days=state.up_days, missing=state.missing)
    return min(share, len(due))


def _history_bienniums(today: date) -> list[str]:
    """Every closed biennium, newest first."""
    return bienniums_in_range(HISTORY_FLOOR, default_last(today))[::-1]


async def _harvest_job(ctx: JobContext) -> JobResult:
    args = ctx.args
    raw_root = Path(args.root) if args.root else get_raw_root()
    text_root = Path(args.text_root) if args.text_root else get_text_root()
    raw = RawStore(raw_root, WSL_SOURCE_SLUG)
    today = _utc_now().astimezone(SITE_TZ).date()
    guard = reserve = None
    if args.mode == MODE_HISTORY:
        if (until := quiet_until(today)) is not None:
            return JobResult.ok({"mode": args.mode, "refused": f"history is quiet until {until}"})
        guard = _history_conflict

        def reserve(state: TextState) -> int:
            return nightly_reserve(raw, state, _utc_now())

        if (reason := guard()) is not None:
            logger.warning("bill_text_history_refused", extra={"reason": reason})
            return JobResult.degraded({"mode": args.mode, "refused": reason})
        bienniums = args.biennium or _history_bienniums(today)
        if adoptable(raw.latest()):
            run = raw.open_run()
            adopt_held(run, raw.latest())
            run.close()
    elif args.biennium:
        return JobResult.failed({"refused": "--biennium is history's: add --mode history"})
    else:
        bienniums = [harvest_biennium(today)]
        await _await_lists(raw, bienniums[0])
    path = lock_path(raw_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    give_up = _utc_now() + LOCK_WAIT
    while True:
        with exclusive_lock(path) as free:
            if free:
                summary = await harvest_text(
                    raw_root,
                    text_root,
                    mode=args.mode,
                    bienniums=bienniums,
                    max_requests=args.max_requests,
                    budget_minutes=args.budget_minutes,
                    reserve=reserve,
                    guard=guard,
                    now=_utc_now,
                )
                return JobResult.degraded(summary) if summary.degraded else JobResult.ok(summary)
        if _utc_now() >= give_up:
            detail = {"mode": args.mode, "skipped": "another job holds the file server's lock"}
            logger.warning("bill_text_lock_held", extra=detail)
            return JobResult.degraded(detail)
        await _sleep(POLL_SECONDS)


def _add_mode(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--mode",
        choices=(MODE_NIGHTLY, MODE_HISTORY),
        default=MODE_NIGHTLY,
        help="nightly (the open biennium, default) or history (closed ones, newest first).",
    )


def job_slug(argv: list[str] | None) -> str:
    """The ledger slug a run records under, by its ``--mode``. Read before the job's own parser,
    which runs inside ``run_job`` once the slug is fixed."""
    parser = argparse.ArgumentParser(
        prog="python -m usa_wa_adapter_legislature.bill_text.harvest", add_help=False
    )
    _add_mode(parser)
    mode = parser.parse_known_args(argv)[0].mode
    return HISTORY_JOB_SLUG if mode == MODE_HISTORY else JOB_SLUG


def _add_args(parser: argparse.ArgumentParser) -> None:
    _add_mode(parser)
    parser.add_argument(
        "--biennium",
        action="append",
        type=biennium_label,
        help="history only: a biennium to visit, in the order given (repeatable; default every "
        f"closed one back to {HISTORY_FLOOR}).",
    )
    parser.add_argument(
        "--max-requests",
        type=int,
        default=None,
        help=(
            "Stop, resumable, after this many requests (default "
            f"{DEFAULT_MAX_REQUESTS[MODE_NIGHTLY]} nightly, "
            f"{DEFAULT_MAX_REQUESTS[MODE_HISTORY]} history), never past the day's {DAILY_CAP}."
        ),
    )
    parser.add_argument(
        "--budget-minutes",
        type=float,
        default=None,
        help=(
            "Stop, resumable, once this many minutes have passed (default "
            f"{DEFAULT_BUDGET_MINUTES[MODE_NIGHTLY]:g} nightly, "
            f"{DEFAULT_BUDGET_MINUTES[MODE_HISTORY]:g} history)."
        ),
    )
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")
    parser.add_argument(
        "--text-root", default=None, help="Text store root (default USA_WA_TEXT_ROOT)."
    )


def main(argv: list[str] | None = None) -> int:
    """Harvest bill and amendment text into the text store.

    Exit ``0`` done, paused or quiet · ``1`` bad arguments or a crash · ``4``
    (:data:`~clearinghouse_core.job.EXIT_DEGRADED`) something the operator should hear about.
    """
    return run_job(
        job_slug(argv),
        _harvest_job,
        argv=argv,
        prog="python -m usa_wa_adapter_legislature.bill_text.harvest",
        description=(
            "Fetch the text of bills and amendments into the text store (#748): the open "
            "biennium nightly, or closed ones as history."
        ),
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
