"""The hourly agenda capture (#67): what each committee meeting has on its agenda, as it changes.

    python -m usa_wa_adapter_legislature.meetings.agenda_capture [--root PATH]

WSL gives a meeting's items only one ``agendaId`` at a time, says nothing of what they were
before, and may answer an empty list once a meeting is cancelled. So a change nobody asked about
in time is gone. The owner's rule (2026-12-28): an agenda can change until one day after its
meeting; in session every upcoming meeting is checked hourly, and changes are kept.

**When an agenda is asked** (:func:`is_due`). In session (``legislative_calendar
.in_regular_session``), hourly from :data:`NEAR` before its meeting; further out, and out of
session, daily. A meeting is *closed* :data:`OPEN_AFTER` past its start (WSL gives no end), asked
once more, and never again. ``RevisedDate`` is not trusted to skip an ask: whether it moves with
the items is untested. A special session is not modelled, so it gets the daily pace.

**Which meetings.** One ``GetCommitteeMeetings`` over the days around now (:func:`upcoming_window`)
shows a meeting added, moved or cancelled since the nightly; the nightly's biennium-long list,
already held, supplies the rest. Its id is its own (``committee-meetings-upcoming:``), so the
meetings datasets never read it.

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
import asyncio
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as day_time
from pathlib import Path
from typing import Any

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import (
    RawRun,
    RawStore,
    adopt_recording,
    get_raw_root,
    research_resource_id,
)
from usa_wa_adapter_legislature.committee_actions.raw_backfill import (
    LOCK_NAME,
    exclusive_lock,
    pipeline_conflict,
)
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.meetings.windows import biennium_window, meetings_resource_id
from usa_wa_adapter_legislature.parsing import parse_committee_meetings
from usa_wa_adapter_legislature.resources import (
    MEETING_ITEMS_RESOURCE_PREFIX,
    UPCOMING_MEETINGS_RESOURCE_PREFIX,
    meeting_items_resource_id,
    upcoming_meetings_resource_id,
)
from usa_wa_adapter_legislature.transport import WSL_BASE_URL, WSLClient, vendored_wsdl
from usa_wa_common.legislative_calendar import (
    SITE_TZ,
    filing_biennium_on,
    in_regular_session,
)

logger = get_logger(__name__)

JOB_SLUG = "wsl-agenda-capture"

#: How far ahead of its meeting an agenda is asked hourly in session.
NEAR = timedelta(days=7)
#: How long after its start a meeting's agenda stays open: the owner's day, plus four hours for
#: the meeting itself, since WSL gives no end time.
OPEN_AFTER = timedelta(hours=28)
HOURLY = timedelta(hours=1)
DAILY = timedelta(days=1)
#: Taken off both, so a timer firing a little early doesn't cost a whole hour or day.
JITTER = timedelta(minutes=10)
#: Past this long closed, a held answer is final whatever :func:`read_asks` can still see.
SETTLED = timedelta(days=7)
#: How far back the manifests are read for what was asked: past :data:`SETTLED` and
#: :data:`OPEN_AFTER` together, so no open or just-closed agenda is forgotten.
LOOKBACK = timedelta(days=10)

#: Agendas asked in one run at most: the budget posted on #67 (2026-12-28). The busiest hour of
#: the 2019-2025 long sessions would have asked 139.
ASKS_PER_RUN = 200
#: Failures in a row that stop a run. Each may take the transport's 30 s timeout (#669).
STOP_AFTER = 3

#: The key, on a run's list entry, naming the agendas it asked whose answers had not changed.
UNCHANGED_KEY = "unchanged_agendas"
#: The audit whose recordings are adopted, once :mod:`clearinghouse_core.research_import` has
#: put them in the store.
RESEARCH_ISSUE = 67

DEFAULT_WAIT_MINUTES = 50.0
#: The nightly is waited for from this long before it is due: a run takes about two minutes.
NIGHTLY_MARGIN = timedelta(minutes=5)

_SERVICE = "CommitteeMeetingService"
_URL = f"{WSL_BASE_URL}/{_SERVICE}.asmx"
#: What every answer to this operation holds, parsed or not; a SOAP fault or an error page
#: does not.
_ANSWER = b"GetCommitteeMeetingItemsResponse"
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


def meeting_start(value: datetime | None) -> datetime | None:
    """A wire ``Date`` as an aware instant. WSL serves the Pacific clock with no offset.

    ``None`` for its ``0001-01-01`` null. Midnight is a day with no stated time (staging reads
    it so too), so the day's end stands in: the agenda must not close before the meeting."""
    if value is None or value.year == 1:
        return None
    if value.time() == day_time(0):
        value += timedelta(days=1)
    return value.replace(tzinfo=SITE_TZ).astimezone(UTC)


def is_due(start: datetime, last: datetime | None, now: datetime, *, in_session: bool) -> bool:
    """Whether the agenda of a meeting starting at ``start``, last answered at ``last``, is
    asked at ``now``."""
    closes = start + OPEN_AFTER
    if last is None:
        return True
    if last >= closes or now >= closes + SETTLED:
        return False
    if now >= closes:
        return True
    every = HOURLY if in_session and start - now <= NEAR else DAILY
    return now - last >= every - JITTER


def alert_due(failing_for: timedelta) -> bool:
    """Whether a failure this old is worth an email: at three hours, then once a day. Rounded,
    so an hourly timer's jitter can't step over the hour."""
    hours = round(failing_for / HOURLY)
    return hours % 24 == 3


def upcoming_window(now: datetime) -> tuple[datetime, datetime]:
    """The days one ``GetCommitteeMeetings`` covers: two back, so a meeting is still listed when
    it closes, and one past :data:`NEAR`. Naive Pacific days, as the operation takes them."""
    today = now.astimezone(SITE_TZ).date()
    return (
        datetime.combine(today - timedelta(days=2), day_time(0)),
        datetime.combine(today + NEAR + timedelta(days=1), day_time(23, 59, 59)),
    )


def _in_session(now: datetime) -> bool:
    return in_regular_session(now.astimezone(SITE_TZ).date())


def is_idle(asks: Asks, list_id: str, now: datetime) -> bool:
    """Out of session one run a day does the work; the timer's others ask nothing, unless
    something is failing."""
    listed = asks.answered.get(list_id)
    return (
        not _in_session(now)
        and not asks.failing
        and listed is not None
        and now - listed < DAILY - JITTER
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
        self.unchanged: list[int] = []
        self.failed: list[str] = []
        self.in_a_row = 0
        self.counters: dict[str, Any] = {
            "in_session": _in_session(now),
            "idle": False,
            "paused": None,
            "listed": 0,
            "undated": 0,
            "adopted": 0,
            "asked": 0,
            "new": 0,
            "changed": 0,
            "unchanged": 0,
            "unparsed": 0,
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

    def failure(self, resource_id: str, event: str) -> None:
        logger.exception(event, extra={"resource_id": resource_id})
        self.counters["errors"] += 1
        self.failed.append(resource_id)
        self.in_a_row += 1

    def adopt(self, run: RawRun, agenda_id: int) -> None:
        """Cite the audit's recording of an agenda the store has no answer for, if it is held."""
        target = meeting_items_resource_id(agenda_id)
        recording = research_resource_id(RESEARCH_ISSUE, f"items_{agenda_id}")
        if target in self.latest or recording not in self.latest:
            return
        adopted = adopt_recording(run, recording, target)
        self.latest[target] = {"sha256": adopted.sha256, "fetched_at": adopted.fetched_at}
        self.counters["adopted"] += 1

    async def ask(self, run: RawRun, agenda_id: int) -> None:
        """Ask for one agenda; keep the answer if it is new or differs from the last."""
        resource_id = meeting_items_resource_id(agenda_id)
        url = f"{_URL}?agendaId={agenda_id}#GetCommitteeMeetingItems"
        self.counters["asked"] += 1
        content_type = "text/xml"
        try:
            fetched = await self.client.fetch_committee_meeting_items(agenda_id)
            wire, content_type = fetched.wire, fetched.content_type
            if not wire:
                raise ValueError("WSL answered with no bytes")
        except Exception:
            wire = self.client.last_wire
            if not wire or _ANSWER not in wire:
                self.failure(resource_id, "wsl_agenda_capture_ask_failed")
                run.record(resource_id, None, url=url, status="err", fetched_at=self.clock())
                return
            logger.exception("wsl_agenda_capture_unparsed", extra={"resource_id": resource_id})
            self.counters["unparsed"] += 1
        self.in_a_row = 0
        sha256, _ = self.store.put_object(wire)
        held = self.latest.get(resource_id)
        if held is not None and held["sha256"] == sha256:
            self.unchanged.append(agenda_id)
            self.counters["unchanged"] += 1
            return
        run.record(resource_id, wire, url=url, content_type=content_type, fetched_at=self.clock())
        self.counters["new" if held is None else "changed"] += 1
        if held is not None:
            logger.info("wsl_agenda_changed", extra={"agenda_id": agenda_id})


async def capture(
    store: RawStore,
    client: Any,
    *,
    now: datetime,
    cap: int = ASKS_PER_RUN,
    parse_meetings: Callable[[bytes], list[dict[str, Any]]] = parse_committee_meetings,
) -> dict[str, Any]:
    """One run at ``now``: list the meetings around it, then ask every agenda that is due, the
    open meetings first and the nearest of them first of all. ``over_cap`` counts the due ones
    left for the next run, ``alert`` names the resources whose failure is worth an email."""
    state = _Capture(store, client, now)
    counters = state.counters
    today = now.astimezone(SITE_TZ).date()
    list_id = upcoming_meetings_resource_id(filing_biennium_on(today))
    if is_idle(state.asks, list_id, now):
        counters["idle"] = True
        return counters
    begin, end = upcoming_window(now)
    listing: dict[str, Any] = {
        "url": f"{_URL}?begin={begin:%Y-%m-%d}&end={end:%Y-%m-%d}#GetCommitteeMeetings",
        "body": None,
        "status": "err",
        "content_type": None,
        "fetched_at": now,
    }
    run = store.open_run(f"{now.strftime(_RUN_ID)}-{secrets.token_hex(3)}")
    try:
        starts = _starts(_held_meetings(store, state.latest, today, parse_meetings))
        try:
            fetched = await client.fetch_committee_meetings(begin, end)
            if not fetched.wire:
                raise ValueError("WSL answered with no bytes")
        except Exception:
            state.failure(list_id, "wsl_agenda_capture_list_failed")
        else:
            listing |= {
                "body": fetched.wire,
                "status": "ok",
                "content_type": fetched.content_type,
            }
            starts |= _starts(fetched.records)
        counters["listed"] = len(starts)
        counters["undated"] = sum(start is None for start in starts.values())

        due: list[tuple[bool, datetime, int]] = []
        for agenda_id, start in starts.items():
            if start is None:
                continue
            state.adopt(run, agenda_id)
            last = state.last_answer(agenda_id)
            if is_due(start, last, now, in_session=counters["in_session"]):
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


async def wait_until_clear(
    busy: Callable[[], str | None],
    *,
    limit: float,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    every: float = 30.0,
) -> str | None:
    """Ask ``busy`` until it has no reason to wait, for at most ``limit`` seconds; its last
    reason, or ``None`` once clear."""
    waited = 0.0
    while reason := busy():
        if waited >= limit:
            return reason
        await sleep(every)
        waited += every
    return None


def _client() -> WSLClient:
    return WSLClient(_SERVICE, wsdl=vendored_wsdl(_SERVICE))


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
    if is_idle(asks, list_id, now):
        return JobResult.ok({"idle": True})

    def busy() -> str | None:
        if not args.no_nightly_guard:
            if reason := pipeline_conflict(datetime.now(UTC), margin=NIGHTLY_MARGIN):
                return reason
        with exclusive_lock(lock) as free:
            return None if free else "another WSL job holds the backfill lock"

    paused = await wait_until_clear(busy, limit=args.wait_minutes * 60)
    if paused is None:
        with exclusive_lock(lock) as free:
            if free:
                counters = await capture(store, _client(), now=datetime.now(UTC))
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
        description="Capture committee-meeting agendas as they change, hourly in session (#67).",
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
