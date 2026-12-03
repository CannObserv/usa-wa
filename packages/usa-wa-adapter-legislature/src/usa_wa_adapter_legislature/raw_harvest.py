"""WSL raw-tier harvest (#304): the daily SOAP set + member fan-out into files.

    python -m usa_wa_adapter_legislature.raw_harvest [--root PATH] [--ttl-days N]

The file-store successor to ``usa_wa_adapter_legislature.refresh``'s Phase-A
pulls (deleted in #412 PR F), feeding the #302 pipeline: the biennium committee roster
(``GetCommittees``), the active-committee snapshot, the full-biennium meeting
window, the sponsor roster, and the per-committee ``GetCommitteeMembers``
fan-out — under the same resource ids the Postgres archive used. Two deliberate
differences from that refresh: the fan-out enumerates committees from the
roster wire fetched *in this run* (parsed offline through the same SOAP
binding), never from Postgres — the raw tier must be buildable with no
database — and nothing here normalizes; bytes in, bytes stored. Every SOAP
call passes through the central WSL rate limiter (#77) inside the transport,
so the sequential fan-out cannot burst the host. Per-resource failures are
contained as ``err`` manifest entries; a dead roster kills only the fan-out.

**The rollover window (#452).** From the day a biennium becomes current until WSL publishes
it, ``GetCommittees`` raises a server fault rather than returning an empty list, so the run
degrades every night. ``ACCEPTED_ROSTER_FAULTS`` names that biennium: while
``sponsors:<biennium>`` answers empty, that one fault exits 0 (logged
``wsl_raw_harvest_accepted_fault``); the night sponsors land, the entry goes stale and
degrades until it is removed — the #333 ``ACCEPTED_OUTAGES`` pattern.

**The WSDL drift check (#563).** The pipeline parses these wires against *vendored* WSDLs, so
a WSL outage cannot fail ``dbt build``. The price is a copy that can go stale; the job compares
the binding its live clients loaded for the night's pulls with the vendored one
(``transport.binding_drift`` — no extra request), and drift degrades the run. Contained like
any harvest failure: the chain still builds and publishes (a wire the vendored binding rejects
re-parses through the live WSDL, ``WSLClient.offline``), and ``OnFailure=`` mails the operator
(MODULES-LEGISLATURE.md § Vendored WSDLs).

**The committee-actions window (#649).** After the daily set, the job runs the nightly
``CommitteeActionService`` pass (``committee_actions.passes.harvest_window``): the filing
biennium's reported-out lists over a few trailing days, and every bill they name.
It reads the roster this run just landed, runs on its own client (whose binding joins the drift
check), keeps its counters under ``committee_actions``, and degrades the run on any loss but
one: a missing roster on a night the rollover acceptance already reports (#649 CR 3). A run
pinned to another biennium asks no window.
"""

from __future__ import annotations

import argparse
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from zeep.exceptions import Fault

from clearinghouse_core.job import JobContext, JobFailure, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import (
    RawRun,
    RawStore,
    RecordOutcome,
    get_raw_root,
    record_fetch,
)
from clearinghouse_domain_legislative.terms import (
    biennium_start_year,
    next_biennium,
    previous_biennium,
)
from usa_wa_adapter_legislature.committee_actions.passes import (
    harvest_window,
    window_degraded,
)
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.meetings.windows import biennium_window, meetings_resource_id
from usa_wa_adapter_legislature.resources import (
    COMMITTEES_RESOURCE_PREFIX,
    COMMITTEES_ROSTER_RESOURCE_PREFIX,
    SPONSORS_RESOURCE_PREFIX,
    committee_members_hist_resource_id,
)
from usa_wa_adapter_legislature.transport import WSL_BASE_URL, WSLClient, binding_drift
from usa_wa_common.legislative_calendar import (
    SITE_TZ,
    filing_biennium_on,
    harvest_biennium,
    term_biennium_on,
)

logger = get_logger(__name__)

#: Stable ledger identity (#178); distinct from the Postgres-tier ``wsl-refresh``.
JOB_SLUG = "wsl-raw-harvest"

SOURCE_SLUG = WSL_SOURCE_SLUG


@dataclass(frozen=True)
class AcceptedRosterFault:
    """A biennium whose ``GetCommittees`` server fault is KNOWN: WSL has not published it.

    Accepted only in the exact rollover shape — the roster raised a SOAP fault (not a
    transport error), it is the run's only error, and ``GetSponsors`` answered with no
    rows. Any second failure, or sponsors that did not land, degrades as before. The
    ``biennium`` is the time box: before it becomes current the entry is dormant, and
    once its sponsors land the entry is stale.
    """

    biennium: str
    reason: str
    issue: str
    observed: str
    #: Every chore WSL publishing unblocks. The stale signal is the only reminder, so
    #: anything not named here is lost with it (the #333 rule).
    follow_up: tuple[str, ...]


#: The rollover faults currently accepted. Empty is the normal state; an entry lives for
#: one rollover window and is removed when it goes stale.
ACCEPTED_ROSTER_FAULTS: tuple[AcceptedRosterFault, ...] = ()


async def harvest_raw(
    root: Path | str,
    *,
    biennium: str | None = None,
    committee_client: Any | None = None,
    meeting_client: Any | None = None,
    sponsor_client: Any | None = None,
    ttl_days: float = 0.0,
    today: date | None = None,
) -> dict[str, int]:
    """Fetch the daily WSL set + member fan-out into the raw store, plus the next biennium's
    rosters while that biennium is still ahead of the clock (``today``, UTC by default)."""
    if biennium is None:
        # The filing biennium (#597): 2027-28 from 2026-12-07, Pacific.
        biennium = harvest_biennium(today)
    today = today or datetime.now(SITE_TZ).date()
    committees = committee_client or WSLClient("CommitteeService")
    meetings = meeting_client or WSLClient("CommitteeMeetingService")
    sponsors = sponsor_client or WSLClient("SponsorService")
    store = RawStore(root, SOURCE_SLUG)
    run = store.open_run()
    counters: dict[str, Any] = {
        "biennium": biennium,
        "fetched": 0,
        "unchanged": 0,
        "skipped_fresh": 0,
        "errors": 0,
        "fanout_skipped": 0,
        "fanout_attempted": 0,
        "fanout_landed": 0,
        "roster_faulted": 0,
        "sponsor_rows": None,
    }
    service = f"{WSL_BASE_URL}/CommitteeService.asmx"
    roster_resource = f"{COMMITTEES_ROSTER_RESOURCE_PREFIX}{biennium}"

    async def fetch_roster() -> Any:
        try:
            return await committees.fetch_committees(biennium)
        except Fault:
            # Which failure, not whether (#452): an unpublished biennium answers a SOAP
            # fault. Re-raised, so record_fetch still contains and counts it.
            counters["roster_faulted"] = 1
            raise

    try:
        try:
            roster = await record_fetch(
                run,
                store,
                roster_resource,
                f"{service}?biennium={biennium}#GetCommittees",
                fetch_roster,
                counters,
                ttl_days,
                log_event="wsl_raw_harvest_fetch_failed",
            )
            await record_fetch(
                run,
                store,
                f"{COMMITTEES_RESOURCE_PREFIX}{biennium}",
                f"{service}#GetActiveCommittees",
                committees.fetch_active_committees,
                counters,
                ttl_days,
                log_event="wsl_raw_harvest_fetch_failed",
            )
            begin, end = biennium_window(biennium)
            await record_fetch(
                run,
                store,
                meetings_resource_id(begin, end),
                f"{WSL_BASE_URL}/CommitteeMeetingService.asmx#GetCommitteeMeetings",
                lambda: meetings.fetch_committee_meetings(begin, end),
                counters,
                ttl_days,
                log_event="wsl_raw_harvest_fetch_failed",
            )
            sponsor = await record_fetch(
                run,
                store,
                f"{SPONSORS_RESOURCE_PREFIX}{biennium}",
                f"{WSL_BASE_URL}/SponsorService.asmx?biennium={biennium}#GetSponsors",
                lambda: sponsors.fetch_sponsors(biennium),
                counters,
                ttl_days,
                log_event="wsl_raw_harvest_fetch_failed",
            )
            counters["sponsor_rows"] = _record_count(sponsor.payload)

            await _fan_out(run, store, biennium, roster, committees, counters, ttl_days)
            counters["outgoing_biennium"] = None
            outgoing = _outgoing(biennium, today)
            if outgoing is not None:
                counters["outgoing_biennium"] = _pass_counters(outgoing)
                await _harvest_rosters(
                    run,
                    store,
                    counters["outgoing_biennium"],
                    committees,
                    sponsors,
                    ttl_days,
                    label="outgoing",
                )
            counters["next_biennium"] = None
            ahead = _ahead_of_clock(biennium, today)
            if ahead is not None:
                # Attached before the pass runs, filled in place: an uncontained failure
                # inside it still reports how far it got (CR 2, #331).
                counters["next_biennium"] = _pass_counters(ahead)
                await _harvest_rosters(
                    run,
                    store,
                    counters["next_biennium"],
                    committees,
                    sponsors,
                    ttl_days,
                    label="next",
                )
        finally:
            # An uncontained failure (corrupt latest.json, cancellation) must not
            # abandon already-fetched wires as unmanifested strays (#302 CR).
            run.close()
    except Exception as exc:
        # The alert must still say how far the run got (#331) — outside the
        # finally, so a failed manifest write is wrapped too (CR 1).
        raise JobFailure(counters) from exc
    logger.info("wsl_raw_harvest_complete", extra=counters)
    return counters


async def _fan_out(
    run: RawRun,
    store: RawStore,
    biennium: str,
    roster: RecordOutcome,
    committees: Any,
    counters: dict[str, Any],
    ttl_days: float,
) -> None:
    """Land each rostered committee's ``GetCommitteeMembers`` for ``biennium``, enumerated
    from the roster wire this run fetched (or the stored one, when TTL-fresh). Counts
    ``fanout_skipped`` / ``fanout_attempted`` / ``fanout_landed`` into ``counters``."""
    service = f"{WSL_BASE_URL}/CommitteeService.asmx"
    roster_resource = f"{COMMITTEES_ROSTER_RESOURCE_PREFIX}{biennium}"
    roster_wire = _roster_wire(store, roster, roster_resource)
    parsed: list[dict] | None = None
    if roster_wire is not None and not roster_wire:
        # The archived form of a benign fault (#82, CR 38): an
        # out-of-coverage biennium returns an EMPTY wire — no committees,
        # not a lost fan-out. The transport's parse raises on zero bytes,
        # so short-circuit exactly as usa_wa_adapter_legislature.parsing does.
        parsed = []
    elif roster_wire is not None:
        try:
            parsed = await committees.parse_committees(roster_wire)
        except Exception:
            # An HTTP-200 roster that does not parse must not abandon the
            # run ledger: contain, skip the fan-out, degrade at job level.
            logger.exception(
                "wsl_raw_harvest_roster_unparseable", extra={"resource_id": roster_resource}
            )
    if parsed is None:
        counters["fanout_skipped"] = 1
        return
    for committee in parsed:
        committee_id = committee.get("Id")
        agency = committee.get("Agency")
        name = committee.get("Name")
        if committee_id is None or not agency or not name:
            logger.warning("wsl_raw_harvest_committee_unkeyed", extra={"record": committee})
            continue
        counters["fanout_attempted"] += 1
        member = await record_fetch(
            run,
            store,
            committee_members_hist_resource_id(biennium, str(committee_id), agency, name),
            f"{service}?biennium={biennium}&committee={committee_id}#GetCommitteeMembers",
            lambda a=agency, n=name: committees.fetch_historical_committee_members(biennium, a, n),
            counters,
            ttl_days,
            log_event="wsl_raw_harvest_fetch_failed",
        )
        if not member.error:
            counters["fanout_landed"] += 1


def _ahead_of_clock(biennium: str, today: date) -> str | None:
    """The biennium after ``biennium`` when it is still ahead of ``today``'s filing biennium,
    else ``None`` (#599 CR 1, #597). "Next" means ahead of now: a run pinned to a past
    biennium (a backfill) must not also land the one after it, which it was never asked for."""
    candidate = next_biennium(biennium)
    if biennium_start_year(candidate) > biennium_start_year(filing_biennium_on(today)):
        return candidate
    return None


def _outgoing(biennium: str, today: date) -> str | None:
    """The biennium before ``biennium`` while its legislators still serve, else ``None``
    (#597, owner 2026-11-24).

    Between the filing flip (first Monday in December) and the term flip, the harvest
    targets the new biennium while the old one's terms run on: its sponsors, roster and
    members are still refreshed, so a December resignation or appointment is captured.
    Only for the run that targets the current filing biennium: a pinned run (a backfill, a
    rehearsal) refreshes nothing else."""
    candidate = previous_biennium(biennium)
    if filing_biennium_on(today) == biennium and term_biennium_on(today) == candidate:
        return candidate
    return None


def _pass_counters(biennium: str) -> dict[str, Any]:
    """A roster pass's own counters, nested under ``next_biennium`` / ``outgoing_biennium``."""
    return {
        "biennium": biennium,
        "sponsor_rows": None,
        "fetched": 0,
        "unchanged": 0,
        "skipped_fresh": 0,
        "errors": 0,
        "roster_unpublished": 0,
        "fanout_skipped": 0,
        "fanout_attempted": 0,
        "fanout_landed": 0,
    }


async def _harvest_rosters(
    run: RawRun,
    store: RawStore,
    counters: dict[str, Any],
    committees: Any,
    sponsors: Any,
    ttl_days: float,
    *,
    label: str,
) -> None:
    """Land the NEXT biennium's rosters from the night WSL publishes them (#599).

    WSL published 2027-28 on 2026-11-24, while 2025-26 was current. So the run asks
    ``GetSponsors(<next>)`` every night and, once it has rows, lands the sponsors, the
    committee roster and its member fan-out under their own (per-biennium) resource ids.
    Never ``GetActiveCommittees`` — it takes no biennium, so it would archive the current
    snapshot under the next id — and never a meetings window.

    "Not yet" is never an error: empty sponsors land nothing (not even the empty wire,
    which says only that the biennium is unpublished), and a ``GetCommittees`` server
    fault while sponsors have rows — the order a biennium can publish in — counts
    ``roster_unpublished``. A transport error, or a fan-out that lands nothing, is an
    outage: counted, and degrading at job level (:func:`_pass_degraded`). ``counters`` is
    its own (:func:`_pass_counters`), filled in place, so the current biennium's stay what
    they always were.

    The same pass refreshes the OUTGOING biennium between the filing flip and the term flip
    (#597, :func:`_outgoing`). ``label`` (``next`` / ``outgoing``) names its log events."""
    biennium = counters["biennium"]
    sponsors_resource = f"{SPONSORS_RESOURCE_PREFIX}{biennium}"
    sponsors_url = f"{WSL_BASE_URL}/SponsorService.asmx?biennium={biennium}#GetSponsors"

    def fresh(resource_id: str) -> bool:
        # A resource landed within the TTL is recorded ``skipped`` by record_fetch without
        # its gate request (CR 3): a fresh ``sponsors:<next>`` already says "published".
        return bool(ttl_days) and store.is_fresh(resource_id, ttl_days=ttl_days)

    fetched: Any = None
    failure: Exception | None = None
    if not fresh(sponsors_resource):
        fetched, failure = await _attempt(lambda: sponsors.fetch_sponsors(biennium))
        if failure is None:
            counters["sponsor_rows"] = _record_count(fetched)
            if counters["sponsor_rows"] is None:
                # Unknown, not empty (CR 4): land nothing, but never stop silently.
                logger.warning(
                    f"wsl_raw_harvest_{label}_rows_unknown", extra={"biennium": biennium}
                )
            if not counters["sponsor_rows"]:
                return
    await record_fetch(
        run,
        store,
        sponsors_resource,
        sponsors_url,
        _replay(fetched, failure),
        counters,
        ttl_days,
        log_event=f"wsl_raw_harvest_{label}_fetch_failed",
    )
    if failure is not None:
        return

    roster_resource = f"{COMMITTEES_ROSTER_RESOURCE_PREFIX}{biennium}"
    roster_payload: Any = None
    if not fresh(roster_resource):
        roster_payload, failure = await _attempt(lambda: committees.fetch_committees(biennium))
        if isinstance(failure, Fault):
            counters["roster_unpublished"] = 1
            return
    roster = await record_fetch(
        run,
        store,
        roster_resource,
        f"{WSL_BASE_URL}/CommitteeService.asmx?biennium={biennium}#GetCommittees",
        _replay(roster_payload, failure),
        counters,
        ttl_days,
        log_event=f"wsl_raw_harvest_{label}_fetch_failed",
    )
    await _fan_out(run, store, biennium, roster, committees, counters, ttl_days)


async def _attempt(fetch: Callable[[], Awaitable[Any]]) -> tuple[Any, Exception | None]:
    """One fetch, its failure caught rather than raised: the caller decides whether it
    is "not yet" (a gate) or an outage (replayed into :func:`record_fetch`)."""
    try:
        return await fetch(), None
    except Exception as exc:
        return None, exc


def _replay(payload: Any, failure: Exception | None) -> Callable[[], Awaitable[Any]]:
    """A fetcher that hands :func:`record_fetch` an attempt already made, so a gated
    fetch is recorded (``ok`` or ``err``) exactly as a direct one would be, with one
    request to WSL."""

    async def fetcher() -> Any:
        if failure is not None:
            raise failure
        return payload

    return fetcher


def _pass_degraded(counters: dict[str, Any] | None) -> bool:
    """The next-biennium pass had an outage (#599): an error, a roster that did not parse,
    or a fan-out that landed nothing. "Not yet" (empty sponsors, a faulting roster) is not."""
    if not counters:
        return False
    fanout_lost = counters["fanout_skipped"] or (
        counters["fanout_attempted"] > 0 and counters["fanout_landed"] == 0
    )
    return bool(counters["errors"] or fanout_lost)


def _record_count(payload: Any) -> int | None:
    """How many rows a landed fetch carried; ``None`` when nothing landed (an error, a
    TTL skip) or the payload carries no derived rows — unknown, never zero."""
    records = getattr(payload, "records", None)
    return None if records is None else len(records)


def _roster_wire(store: RawStore, roster: Any, resource_id: str) -> bytes | None:
    """The roster wire the member fan-out enumerates from: this run's fetch, or
    the stored latest wire when the roster was TTL-fresh — a fresh roster must
    not suppress the members' own TTL/retry decisions (#302 CR)."""
    if roster.payload is not None:
        return roster.payload.wire
    if roster.skipped_fresh:
        entry = store.latest().get(resource_id)
        if entry and entry.get("sha256"):
            path = store.object_path(entry["sha256"])
            if path.is_file():
                return path.read_bytes()
    return None


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")
    parser.add_argument(
        "--ttl-days",
        type=float,
        default=0.0,
        help="Skip resources fetched ok within N days (0 = always fetch, the daily default).",
    )


def _degraded(counters: dict[str, Any]) -> bool:
    landed_nothing = counters["fetched"] == 0 and counters["skipped_fresh"] == 0
    every_attempt_failed = counters["errors"] > 0 and counters["fetched"] == 0
    fanout_lost = counters.get("fanout_skipped") or (
        counters.get("fanout_attempted", 0) > 0 and counters.get("fanout_landed", 0) == 0
    )
    return bool(landed_nothing or every_attempt_failed or fanout_lost)


def _rollover_signature(counters: dict[str, Any]) -> bool:
    """The run failed exactly as an unpublished biennium makes it fail (#452): the roster's
    SOAP fault is the only error, everything else landed, and the lost fan-out is that
    roster's — and ``GetSponsors`` answered with no rows."""
    return (
        counters.get("roster_faulted") == 1
        and counters["errors"] == 1
        and counters["fetched"] > 0
        and counters.get("fanout_attempted", 0) == 0
        and counters.get("sponsor_rows") == 0
    )


def _window_awaits_roster(counters: dict[str, Any]) -> bool:
    """The committee-actions window's only loss is a roster the store never had, on a night
    the roster itself faulted (#649 CR 3): the unpublished biennium the rollover acceptance
    already reports (#452), not a second outage. Whether that night exits 0 stays the
    acceptance's decision."""
    window = counters.get("committee_actions") or {}
    return bool(
        counters.get("roster_faulted") == 1
        and window.get("roster_missing")
        and not window.get("failed")
        and not window["lists"]["errors"]
        and not window["actions"]["errors"]
    )


def job_outcome(
    counters: dict[str, Any],
    *,
    accepted: tuple[AcceptedRosterFault, ...] = ACCEPTED_ROSTER_FAULTS,
) -> JobResult:
    """Degraded when the source landed nothing, when every attempted fetch
    failed (a TTL-masked outage), or when the member fan-out was lost — #49
    alerting must fire for each of these real degradations (#302 CR).

    Fan-out loss has two shapes (CR 38/39): the roster wire unusable
    (``fanout_skipped``, parse-level) and every member fetch erroring
    (``fanout_attempted`` with nothing landed, fetch-level). A benign empty
    roster attempts no fan-out and is NOT a loss.

    An acceptance for this run's biennium (#452) turns the rollover signature into
    ``ok``, logged at WARNING. Once that biennium's sponsors land the acceptance is a
    false claim: it degrades the run and names its follow-ups in ``stale_acceptances``,
    whatever else the run did — what forces its removal.

    A drifted WSDL binding (``wsdl_drift``, #563) degrades whatever else the run did — no
    acceptance covers it: the vendored copy the offline parse uses is stale until replaced.
    A drift check that itself crashed (``wsdl_check_failed``) degrades likewise.
    """
    live = [a for a in accepted if a.biennium == counters.get("biennium")]
    sponsor_rows = counters.get("sponsor_rows")
    stale = live if sponsor_rows else []
    degraded = _degraded(counters)
    accepting = live if degraded and _rollover_signature(counters) else []
    reported = dict(counters)
    reported["accepted_faults"] = [a.biennium for a in accepting]
    reported["stale_acceptances"] = [a.biennium for a in stale]

    if stale:
        logger.warning(
            "wsl_raw_harvest_acceptance_stale",
            extra={
                "bienniums": reported["stale_acceptances"],
                "issues": [a.issue for a in stale],
                "detail": "WSL published the biennium's sponsors — this acceptance is now false",
                "follow_up": [step for a in stale for step in a.follow_up],
            },
        )
    if accepting:
        logger.warning(
            "wsl_raw_harvest_accepted_fault",
            extra={
                "bienniums": reported["accepted_faults"],
                "issues": [a.issue for a in accepting],
                "observed": [a.observed for a in accepting],
            },
        )
    drift = counters.get("wsdl_drift") or []
    if drift:
        logger.error(
            "wsl_raw_harvest_wsdl_drift",
            extra={
                "services": drift,
                "issue": "#563",
                "detail": "the live WSDL binding differs from the vendored copy the parse uses",
                "follow_up": "docs/MODULES-LEGISLATURE.md § Vendored WSDLs",
            },
        )
    passes_degraded = False
    if window_degraded(counters.get("committee_actions")) and not _window_awaits_roster(counters):
        passes_degraded = True
        logger.warning(
            "wsl_raw_harvest_committee_actions_degraded",
            extra={"committee_actions": counters["committee_actions"], "issue": "#649"},
        )
    for key, issue in (("next_biennium", "#599"), ("outgoing_biennium", "#597")):
        if _pass_degraded(counters.get(key)):
            passes_degraded = True
            logger.warning(
                f"wsl_raw_harvest_{key}_degraded", extra={key: counters[key], "issue": issue}
            )
    if (
        drift
        or counters.get("wsdl_check_failed")
        or stale
        or passes_degraded
        or (degraded and not accepting)
    ):
        return JobResult.degraded(reported)
    return JobResult.ok(reported)


def _site_today() -> date:
    """Today on the site's (Pacific) calendar — the day the filing rule reads (#597)."""
    return datetime.now(SITE_TZ).date()


async def _committee_actions(root: Path, client: WSLClient, biennium: str) -> dict[str, Any]:
    """The nightly ``CommitteeActionService`` window (#649), for the run's own biennium only:
    a run pinned elsewhere (a rehearsal) refreshes nothing else, as the roster passes don't."""
    today = _site_today()
    current = filing_biennium_on(today)
    if biennium != current:
        return {"biennium": current, "window": None, "pinned": biennium}
    return await harvest_window(RawStore(root, SOURCE_SLUG), client, today=today)


async def _harvest_job(ctx: JobContext) -> JobResult:
    root = Path(ctx.args.root) if ctx.args.root else get_raw_root()
    committees = WSLClient("CommitteeService")
    meetings = WSLClient("CommitteeMeetingService")
    sponsors = WSLClient("SponsorService")
    actions = WSLClient("CommitteeActionService")
    counters = await harvest_raw(
        root,
        ttl_days=ctx.args.ttl_days,
        committee_client=committees,
        meeting_client=meetings,
        sponsor_client=sponsors,
    )
    # After the roster landed: the window reads it from the store (#649).
    counters["committee_actions"] = await _committee_actions(root, actions, counters["biennium"])
    # After the pulls, on the bindings they loaded: the check costs WSL no request (#563).
    try:
        counters.update(binding_drift((committees, meetings, sponsors, actions)))
    except Exception:
        # The wires already landed: a crashing check degrades the run, counters intact.
        logger.exception("wsl_raw_harvest_wsdl_check_failed", extra={"issue": "#563"})
        counters["wsdl_check_failed"] = 1
    return job_outcome(counters)


def main(argv: list[str] | None = None) -> int:
    """Harvest the daily WSL SOAP set into the raw store."""
    return run_job(
        JOB_SLUG,
        _harvest_job,
        argv=argv,
        prog="python -m usa_wa_adapter_legislature.raw_harvest",
        description="Fetch the daily WSL SOAP set + member fan-out into the raw file store (#304).",
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
