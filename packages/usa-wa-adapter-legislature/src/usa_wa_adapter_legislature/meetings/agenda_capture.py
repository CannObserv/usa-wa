"""The hourly agenda capture (#67): what each committee meeting has on its agenda, as it changes.

    python -m usa_wa_adapter_legislature.meetings.agenda_capture [--root PATH]

WSL gives a meeting's items only one ``agendaId`` at a time, says nothing of what they were
before, and may answer an empty list once a meeting is cancelled. So a change nobody asked about
in time is gone. The owner's rule (2026-12-28, 12-29): an agenda can change until one day after
its meeting, every future meeting is checked, and changes are kept.

**The list first.** One ``GetCommitteeMeetings`` an hour covers every future meeting
(:func:`upcoming_window`), and its cost does not grow with them. An agenda whose listing moved
since the last list (a new ``RevisedDate``, time, room or cancellation), or whose meeting left the
list, is *flagged*: asked at once, however far out (:func:`flag`).

**Then the agendas** (:func:`is_due`). Hourly from :data:`NEAR` before the meeting: WSL posts on
Wednesday afternoon or evening, Pacific, through the Sunday of the next week, and :data:`NEAR`
spans that from Wednesday noon. Every :data:`FAR_EVERY` further out. The same all year, because a
special session is called on short notice and nothing we hold would say so. A meeting is *closed*
:data:`OPEN_AFTER` past its start (WSL gives no end), asked once more, and never again.

**The listing only ever adds an ask.** It would spare most near-term ones if ``RevisedDate`` moved
with every agenda edit. The nightly lists suggest so (18 times by 2026-12-28 it moved and nothing
else did) but can't show it. ``changed_unflagged`` counts the changes the listing missed: at zero
over a few busy weeks, the hourly asks can go.

**Which meetings.** The nightly's biennium-long list, already held, supplies what the hourly one
leaves out. The hourly list's id is its own (``committee-meetings-upcoming:``), so the meetings
datasets never read it.

**What is kept.** An entry per *changed* answer. An unchanged one is only an id, in the run's
list entry (:data:`UNCHANGED_KEY`): a session is about 150,000 asks, and an entry each would more
than double the store's manifests. So a run's list entry says when each of its agendas was last
confirmed. The wire is the record: an answer the vendored binding can't parse is kept too.
The audit's own recordings (``docs/research/cassettes/67``) are adopted once imported (#728),
never asked for again.

**Never beside another WSL job.** The courtesy interval holds within one process, so the run
takes the shared backfill lock, and waits for the nightly or a backfill to finish rather than
lose the hour. It binds to the vendored WSDL (#563): WSL sees only the counted requests.

**Failures.** Three in a row stop the run: an outage costs a few requests an hour. A failed ask is
due again next hour. The run is ``degraded`` (one email) when a resource has failed for three
hours, then once a day (:func:`alert_due`), and ``ok`` otherwise, a pause included.
"""

from __future__ import annotations

import argparse
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as day_time
from pathlib import Path
from typing import Any

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawRun, RawStore, get_raw_root
from usa_wa_adapter_legislature.committee_actions.raw_backfill import (
    LOCK_NAME,
    exclusive_lock,
)
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.meetings.agendas import (
    SERVICE_URL,
    STOP_AFTER,
    adopt_agenda,
    ask_agenda,
    meeting_start,
    meetings_client,
    wait_until_clear,
    wsl_busy,
)
from usa_wa_adapter_legislature.meetings.windows import biennium_window, meetings_resource_id
from usa_wa_adapter_legislature.parsing import parse_committee_meetings
from usa_wa_adapter_legislature.resources import (
    MEETING_ITEMS_RESOURCE_PREFIX,
    UPCOMING_MEETINGS_RESOURCE_PREFIX,
    meeting_items_resource_id,
    upcoming_meetings_resource_id,
)
from usa_wa_common.legislative_calendar import (
    SITE_TZ,
    filing_biennium_on,
)

logger = get_logger(__name__)

JOB_SLUG = "wsl-agenda-capture"

#: How far ahead of its meeting an agenda is asked hourly: from Wednesday noon, before WSL posts,
#: to the end of the Sunday of the next week is eleven and a half days.
NEAR = timedelta(days=12)
#: How often one further out is asked, unless its listing moves.
FAR_EVERY = timedelta(hours=8)
#: How far ahead the hourly list looks: past every meeting WSL has listed so far.
AHEAD = timedelta(days=365)
#: How long after its start a meeting's agenda stays open: the owner's day, plus four hours for
#: the meeting itself, since WSL gives no end time.
OPEN_AFTER = timedelta(hours=28)
HOURLY = timedelta(hours=1)
#: Taken off both, so a timer firing a little early doesn't cost a whole interval.
JITTER = timedelta(minutes=10)
#: Past this long closed, a held answer is final whatever :func:`read_asks` can still see.
SETTLED = timedelta(days=7)
#: How far back the manifests are read for what was asked: past :data:`SETTLED` and
#: :data:`OPEN_AFTER` together, so no open or just-closed agenda is forgotten.
LOOKBACK = timedelta(days=10)

#: Agendas asked in one run at most, about two and a half minutes of WSL. The busiest hour of the
#: 2019-2025 sessions would have asked 172. Past it the farthest meetings wait an hour.
ASKS_PER_RUN = 300
#: The key, on a run's list entry, naming the agendas it asked whose answers had not changed.
UNCHANGED_KEY = "unchanged_agendas"
DEFAULT_WAIT_MINUTES = 50.0
#: The nightly is waited for from this long before it is due: a run takes about two minutes.
NIGHTLY_MARGIN = timedelta(minutes=5)

_RUN_ID = "%Y%m%dT%H%M%S"


@dataclass
class Asks:
    """What recent runs asked: when each resource last answered, and since when one that has not
    answered since has been failing."""

    answered: dict[str, datetime] = field(default_factory=dict)
    failing: dict[str, datetime] = field(default_factory=dict)


def _instant(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp)


def read_asks(store: RawStore, since: datetime) -> Asks:
    """This job's asks in every manifest opened from ``since`` on. A run id begins with its
    start time, so older manifests are never opened."""
    asks = Asks()
    first = since.strftime(_RUN_ID)
    for path in store.manifest_paths():
        if path.name < first:
            continue
        for entry in store.read_manifest(path)["entries"]:
            resource_id = entry["resource_id"]
            if not resource_id.startswith(
                (MEETING_ITEMS_RESOURCE_PREFIX, UPCOMING_MEETINGS_RESOURCE_PREFIX)
            ):
                continue
            at = _instant(entry["fetched_at"])
            confirmed = [meeting_items_resource_id(i) for i in entry.get(UNCHANGED_KEY, ())]
            if entry["status"] == "ok":
                confirmed.append(resource_id)
            else:
                asks.failing.setdefault(resource_id, at)
            for answered in confirmed:
                asks.answered[answered] = max(at, asks.answered.get(answered, at))
                asks.failing.pop(answered, None)
    return asks


def is_due(start: datetime, last: datetime | None, now: datetime, *, flagged: bool = False) -> bool:
    """Whether the agenda of a meeting starting at ``start``, last answered at ``last``, is
    asked at ``now``. ``flagged`` asks an open one whatever its interval."""
    closes = start + OPEN_AFTER
    if last is None:
        return True
    if last >= closes or now >= closes + SETTLED:
        return False
    if flagged or now >= closes:
        return True
    every = HOURLY if start - now <= NEAR else FAR_EVERY
    return now - last >= every - JITTER


def alert_due(failing_for: timedelta) -> bool:
    """Whether a failure this old is worth an email: at three hours, then once a day. Rounded,
    so an hourly timer's jitter can't step over the hour."""
    hours = round(failing_for / HOURLY)
    return hours % 24 == 3


def upcoming_window(now: datetime) -> tuple[datetime, datetime]:
    """The days one ``GetCommitteeMeetings`` covers: two back, so a meeting is still listed when
    it closes, to :data:`AHEAD`. Naive Pacific days, as the operation takes them."""
    today = now.astimezone(SITE_TZ).date()
    return (
        datetime.combine(today - timedelta(days=2), day_time(0)),
        datetime.combine(today + AHEAD, day_time(23, 59, 59)),
    )


def _held_meetings(
    store: RawStore,
    latest: dict[str, dict],
    today: date,
    parse_meetings: Callable[[bytes], list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """The nightly's newest list of the whole filing biennium; none before the first one."""
    held = latest.get(meetings_resource_id(*biennium_window(filing_biennium_on(today))))
    return parse_meetings(store.read_object(held["sha256"])) if held else []


@dataclass
class Flags:
    """What the hourly list says against the one before it."""

    #: Agendas whose listing moved, or whose meeting left the list.
    moved: set[int] = field(default_factory=set)
    #: Agendas listed alike in both.
    steady: set[int] = field(default_factory=set)
    #: When the meetings that left were to start.
    left: dict[int, datetime | None] = field(default_factory=dict)


def flag(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> Flags:
    """Compare two lists' records. A meeting only in ``after`` is neither: it is new here, so
    it is due anyway."""
    old = {int(r["AgendaId"]): r for r in before}
    new = {int(r["AgendaId"]): r for r in after}
    gone = old.keys() - new.keys()
    both = old.keys() & new.keys()
    steady = {i for i in both if old[i] == new[i]}
    return Flags(
        moved=(both - steady) | gone,
        steady=steady,
        left=_starts([old[i] for i in sorted(gone)]),
    )


def _starts(records: list[dict[str, Any]]) -> dict[int, datetime | None]:
    return {int(r["AgendaId"]): meeting_start(r.get("Date")) for r in records}


class _Capture:
    """One run: its manifest, its clock and its counters."""

    def __init__(self, store: RawStore, client: Any, now: datetime) -> None:
        self.store = store
        self.client = client
        self.now = now
        self._began = time.monotonic()
        self.latest = store.latest()
        self.asks = read_asks(store, now - LOOKBACK)
        self.flags = Flags()
        self.unchanged: list[int] = []
        self.failed: list[str] = []
        self.in_a_row = 0
        self.counters: dict[str, Any] = {
            "paused": None,
            "nightly_list": None,
            "listed": 0,
            "undated": 0,
            "flagged": 0,
            "adopted": 0,
            "asked": 0,
            "new": 0,
            "changed": 0,
            "changed_unflagged": 0,
            "unchanged": 0,
            "errors": 0,
            "over_cap": 0,
            "stopped": False,
            "alert": [],
        }

    def clock(self) -> datetime:
        return self.now + timedelta(seconds=time.monotonic() - self._began)

    def last_answer(self, agenda_id: int) -> datetime | None:
        """When the agenda last answered: a recent ask, or the newest answer held."""
        resource_id = meeting_items_resource_id(agenda_id)
        held = self.latest.get(resource_id)
        known = [self.asks.answered.get(resource_id), held and _instant(held["fetched_at"])]
        return max((at for at in known if at), default=None)

    def is_flagged(self, agenda_id: int) -> bool:
        """Its listing moved, or an ask failed and nothing has answered since: a flag lasts one
        list, so the retry can't rest on it."""
        failing = meeting_items_resource_id(agenda_id) in self.asks.failing
        return failing or agenda_id in self.flags.moved

    def compare(self, list_id: str, wire: bytes, parse: Callable[..., Any]) -> None:
        """Set ``flags`` from the last hourly list held and this one, both read by ``parse``, so
        a difference is WSL's. One it can't read flags nothing: the intervals still hold."""
        held = self.latest.get(list_id)
        if held is None:
            return
        try:
            self.flags = flag(parse(self.store.read_object(held["sha256"])), parse(wire))
        except Exception:
            logger.exception("wsl_agenda_lists_not_compared", extra={"resource_id": list_id})

    def failure(self, resource_id: str) -> None:
        self.counters["errors"] += 1
        self.failed.append(resource_id)
        self.in_a_row += 1

    async def ask(self, run: RawRun, agenda_id: int) -> None:
        """Ask for one agenda, counting what came of it."""
        resource_id = meeting_items_resource_id(agenda_id)
        self.counters["asked"] += 1
        kept = await ask_agenda(
            run,
            self.store,
            self.client,
            agenda_id,
            held=self.latest.get(resource_id),
            at=self.clock(),
        )
        if kept == "failed":
            self.failure(resource_id)
            return
        self.in_a_row = 0
        self.counters[kept] += 1
        if kept == "unchanged":
            self.unchanged.append(agenda_id)
        elif kept == "changed":
            unflagged = agenda_id in self.flags.steady
            self.counters["changed_unflagged"] += unflagged
            logger.info(
                "wsl_agenda_changed", extra={"agenda_id": agenda_id, "unflagged": unflagged}
            )


async def capture(
    store: RawStore,
    client: Any,
    *,
    now: datetime,
    cap: int = ASKS_PER_RUN,
    parse_meetings: Callable[[bytes], list[dict[str, Any]]] = parse_committee_meetings,
) -> dict[str, Any]:
    """One run at ``now``: list the meetings from it on, then ask every agenda that is due, the
    open meetings first and the nearest of them first of all. ``over_cap`` counts the due ones
    left for the next run, ``alert`` names the resources whose failure is worth an email."""
    state = _Capture(store, client, now)
    counters = state.counters
    today = now.astimezone(SITE_TZ).date()
    list_id = upcoming_meetings_resource_id(filing_biennium_on(today))
    begin, end = upcoming_window(now)
    listing: dict[str, Any] = {
        "url": f"{SERVICE_URL}?begin={begin:%Y-%m-%d}&end={end:%Y-%m-%d}#GetCommitteeMeetings",
        "body": None,
        "status": "err",
        "content_type": None,
        "fetched_at": now,
    }
    run = store.open_run(f"{now.strftime(_RUN_ID)}-{secrets.token_hex(3)}")
    try:
        try:
            starts = _starts(_held_meetings(store, state.latest, today, parse_meetings))
        except Exception:
            # The hourly list below still holds every meeting near enough to be asked hourly.
            logger.exception("wsl_agenda_nightly_list_unreadable")
            counters["nightly_list"] = "unreadable"
            starts = {}
        try:
            fetched = await client.fetch_committee_meetings(begin, end)
            if not fetched.wire:
                raise ValueError("WSL answered with no bytes")
        except Exception:
            logger.exception("wsl_agenda_list_failed", extra={"resource_id": list_id})
            state.failure(list_id)
        else:
            listing |= {
                "body": fetched.wire,
                "status": "ok",
                "content_type": fetched.content_type,
            }
            state.compare(list_id, fetched.wire, parse_meetings)
            starts |= state.flags.left | _starts(fetched.records)
        counters["listed"] = len(starts)
        counters["undated"] = sum(start is None for start in starts.values())

        due: list[tuple[bool, datetime, int]] = []
        for agenda_id, start in starts.items():
            if start is None:
                continue
            counters["adopted"] += adopt_agenda(run, state.latest, agenda_id)
            last = state.last_answer(agenda_id)
            flagged = state.is_flagged(agenda_id)
            if is_due(start, last, now, flagged=flagged):
                counters["flagged"] += flagged
                due.append((now >= start + OPEN_AFTER, start, agenda_id))
        due.sort()
        for _, _, agenda_id in due[:cap]:
            if state.in_a_row >= STOP_AFTER:
                counters["stopped"] = True
                break
            await state.ask(run, agenda_id)
        skipped = [agenda_id for _, _, agenda_id in due[cap:]]
        counters["over_cap"] = len(skipped)
        counters["alert"] = [
            resource_id
            for resource_id in state.failed
            if alert_due(now - state.asks.failing.get(resource_id, now))
        ] + [
            meeting_items_resource_id(agenda_id)
            for agenda_id in skipped
            if (last := state.last_answer(agenda_id)) and alert_due(now - last)
        ]
    finally:
        # Last, so it can name every agenda confirmed; in ``finally``, so a crash keeps what
        # was fetched and what was asked.
        run.record(list_id, **listing, extra={UNCHANGED_KEY: sorted(state.unchanged)})
        run.close()
    logger.info("wsl_agenda_capture_complete", extra={"counters": counters})
    return counters


async def _capture_job(ctx: JobContext) -> JobResult:
    args = ctx.args
    store = RawStore(Path(args.root) if args.root else get_raw_root(), WSL_SOURCE_SLUG)
    if not store.latest():
        refused = f"no live raw store under {store.root}: set USA_WA_RAW_ROOT or --root"
        return JobResult.failed({"refused": refused})
    lock = store.source_dir / LOCK_NAME
    now = datetime.now(UTC)
    list_id = upcoming_meetings_resource_id(filing_biennium_on(now.astimezone(SITE_TZ).date()))
    asks = read_asks(store, now - LOOKBACK)

    def busy() -> str | None:
        return wsl_busy(lock, None if args.no_nightly_guard else NIGHTLY_MARGIN)

    paused = await wait_until_clear(busy, limit=args.wait_minutes * 60)
    if paused is None:
        with exclusive_lock(lock) as free:
            if free:
                counters = await capture(store, meetings_client(), now=datetime.now(UTC))
                return JobResult.degraded(counters) if counters["alert"] else JobResult.ok(counters)
        paused = "another WSL job took the backfill lock"
    counters = {"paused": paused}
    logger.warning("wsl_agenda_capture_paused", extra={"counters": counters})
    # A guard that never clears loses hours as surely as an outage: same alert rule.
    listed = asks.answered.get(list_id)
    if listed is not None and alert_due(datetime.now(UTC) - listed):
        return JobResult.degraded(counters)
    return JobResult.ok(counters)


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")
    parser.add_argument(
        "--wait-minutes",
        type=float,
        default=DEFAULT_WAIT_MINUTES,
        help="How long to wait for the nightly or a WSL backfill to finish.",
    )
    parser.add_argument(
        "--no-nightly-guard",
        action="store_true",
        help="Skip the systemd check: only on a host without usa-wa-pipeline's units.",
    )


def main(argv: list[str] | None = None) -> int:
    """Capture every due committee-meeting agenda into the raw store."""
    return run_job(
        JOB_SLUG,
        _capture_job,
        argv=argv,
        prog="python -m usa_wa_adapter_legislature.meetings.agenda_capture",
        description="Capture committee-meeting agendas as they change, hourly (#67).",
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
