"""SOS raw-tier harvest (#304): the legislative results wires into the file store.

    python -m usa_wa_adapter_sos.raw_harvest [--root PATH] [--ttl-days N]

The file-store successor to the Postgres-tier Phase-A job (``sos-archive-refresh``,
deleted in #412 PR F), feeding the #302 pipeline: for each election year seating the
biennium, the legislative results export, written as a pristine wire under the
resource id the Postgres archive used (``sos-legresults:<date>``) into its source
slice (``usa_wa_sos_results``). A failed cohort is contained as an ``err``
manifest entry; the store closes its run manifest regardless.

**The filings source is retired (#333).** It fetched votewa's WhoFiled export,
which serves 2008–2018 only: SOS moved filings to Power BI from 2020, a fact
``coverage.py`` declares as ``absent``. This harvest asked only for the biennium's
years, all 2020 on, so it never landed a wire. Its ``usa_wa_sos`` Source row and
coverage claims stay, so the retirement remains an answer the API can give.

**The election JSON (#600).** A year the results platform serves (2026+) also archives
the platform's election JSON as ``sos-election:<date>`` beside its results: its
``isOfficialResults`` flag dates certification. Evidence only, so it joins no counter.

**Early capture (#135).** From the day after the NEXT biennium's seating
general (``start + 1``), that year is fetched too: election-night returns, then
the certified export (~early Dec), each land as a new sha256 of the same
resource rather than waiting for the Jan 1 rollover. Raw capture only: the
House Position join seats a ballot only through the sponsor roster of the
biennium it seats, which has none until the rollover.

**Only a held general (#715).** The biennium's odd-year general is fetched from the day after
it is held, the lookahead's rule: until then neither results host serves it, and asking logged
a nightly 404 as ``errors=1`` (2026-12-07 to the fix, after #597 moved the harvest onto 2027-28).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from clearinghouse_core.job import JobContext, JobFailure, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawRun, RawStore, get_raw_root, record_fetch
from usa_wa_adapter_sos.coverage import SOS_RESULTS_SOURCE_SLUG
from usa_wa_adapter_sos.results.resources import election_resource_id, legresults_resource_id
from usa_wa_adapter_sos.results.transport import SOSResultsClient, general_election_date
from usa_wa_common.elections import (
    election_years_for_biennium,
    held_election_years,
    lookahead_election_year,
)
from usa_wa_common.legislative_calendar import harvest_biennium

logger = get_logger(__name__)

#: Stable ledger identity (#178); distinct from the Postgres-tier SOS jobs.
JOB_SLUG = "sos-raw-harvest"


@dataclass(frozen=True)
class AcceptedOutage:
    """A source whose total failure is KNOWN, tracked, and not worth an alert.

    ``source`` names one of :data:`SOURCES` — the granularity
    :func:`_source_degraded` works at, and deliberately no finer. The counters
    record that a source landed nothing; they do not carry the reason, so this
    cannot be narrowed to a particular HTTP status without plumbing error
    detail through the whole harvest. The consequence is stated rather than
    hidden: while an acceptance stands, a *different* cause of total failure in
    that same source is also accepted. What bounds it is the staleness rule —
    the acceptance survives only as long as the source keeps landing nothing.
    """

    source: str
    reason: str
    issue: str
    #: Every chore the source's RECOVERY unblocks, not just this entry's own
    #: removal. The staleness signal fires exactly once, so anything not named
    #: here is lost with it — and the follow-ups an outage defers are precisely
    #: the ones nobody remembers when the outage ends.
    follow_up: tuple[str, ...]
    #: When the outage was first observed. Not enforced — an acceptance expires
    #: by the source RECOVERING, not by the calendar — but it dates the claim so
    #: a reader can see how long this has been standing.
    observed: str


#: The sources this harvest fetches, each judged on its own (#302 CR).
SOURCES = ("results",)

#: The outages currently accepted. Empty is the normal state.
#:
#: This is the ``parity_wsl.ACCEPTED`` idiom: an exemption lives in code with a
#: named reason and an issue, and goes stale loudly. Alert fatigue is how #49
#: alerting dies (see ``parity_registry``), and a nightly email nobody can act
#: on is how it starts.
#:
#: Its only entry so far, the WhoFiled "outage" (#333, 2026-09-03 to 2026-12),
#: was the export's declared retirement, and the cure was retiring the source.
#: Before waiving a source here, check its ``coverage.py`` claims: a request into
#: an ``absent`` span is a harvest bug, not an outage.
ACCEPTED_OUTAGES: tuple[AcceptedOutage, ...] = ()


async def harvest_raw(
    root: Path | str,
    *,
    biennium: str | None = None,
    results_client: Any | None = None,
    ttl_days: float = 0.0,
    today: date | None = None,
) -> dict[str, int]:
    """Fetch the biennium's results wires into the raw store.

    Plus the next biennium's seating year once that election is held (#135): ``today``
    decides both, and defaults to the UTC date."""
    if biennium is None:
        # The filing biennium (#597): 2027-28 from 2026-12-07, Pacific.
        biennium = harvest_biennium(today)
    today = today or datetime.now(UTC).date()
    results = results_client or SOSResultsClient()
    lookahead = lookahead_election_year(biennium, today=today)
    era_years = election_years_for_biennium(biennium)
    # an odd-year general no host serves until it is held (#715)
    held = held_election_years(era_years, today=today)
    years = [*held, *([lookahead] if lookahead is not None else [])]
    results_counters = {"fetched": 0, "unchanged": 0, "skipped_fresh": 0, "errors": 0}
    # from the client actually fetching when it can say (CR 45)
    results_url_source = results if hasattr(results, "export_index_url") else SOSResultsClient()

    try:
        results_store = RawStore(root, SOS_RESULTS_SOURCE_SLUG)
        results_run = results_store.open_run()
        try:
            for year in years:
                outcome = await record_fetch(
                    results_run,
                    results_store,
                    legresults_resource_id(year),
                    # the export index the traversal starts from — computable and real; a
                    # platform payload's own URL replaces it in the record (#575)
                    results_url_source.export_index_url(general_election_date(year)),
                    lambda y=year: results.fetch_legislative_results(y),
                    results_counters,
                    ttl_days,
                    log_event="sos_raw_harvest_cohort_failed",
                )
                _record_election(results_run, year, outcome.payload)
        finally:
            results_run.close()
    except Exception as exc:
        # The alert must still say how far the run got (#331) — the wrap sits
        # outside the finally, so a failed manifest write is wrapped too (CR 1).
        raise JobFailure(_summarize(results_counters)) from exc

    counters = _summarize(results_counters)
    logger.info(
        "sos_raw_harvest_complete",
        extra={
            "biennium": biennium,
            "lookahead_year": lookahead,
            # what was asked for, and what waits for its November (#715 CR 1)
            "years": years,
            "pending_years": [y for y in era_years if y not in held],
            "summary": counters,
        },
    )
    return counters


def _record_election(run: RawRun, year: int, payload: Any) -> None:
    """Archive the platform election JSON a results fetch read (#600): its
    ``isOfficialResults`` flag dates certification. Evidence beside the results, so it
    joins no counter: the results cohort's own fetch already says whether the year landed."""
    election = getattr(payload, "election", None)
    if election is None:
        return
    run.record(
        election_resource_id(year), election, url=payload.url, content_type="application/json"
    )


def _summarize(results: dict[str, int]) -> dict[str, Any]:
    """The totals, plus each source's own counters under its name — one shape for
    a completed run and a raised one (#331)."""
    counters: dict[str, Any] = dict(results)
    counters["results"] = results
    return counters


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")
    parser.add_argument(
        "--ttl-days",
        type=float,
        default=0.0,
        help="Skip resources fetched ok within N days (0 = always fetch, the daily default).",
    )


def _source_degraded(source: dict[str, int]) -> bool:
    landed_nothing = source["fetched"] == 0 and source["skipped_fresh"] == 0
    every_attempt_failed = source["errors"] > 0 and source["fetched"] == 0
    return landed_nothing or every_attempt_failed


def job_outcome(
    counters: dict[str, Any],
    *,
    accepted: tuple[AcceptedOutage, ...] = ACCEPTED_OUTAGES,
) -> JobResult:
    """Degraded when a source landed nothing or lost every attempted fetch
    (#302 CR): per-source outage semantics.

    An outage named in ``accepted`` does not degrade the run — it is counted in
    ``accepted_outages`` and logged at WARNING, so it stays legible in the
    journal while the nightly stops mailing about it (#333).

    **An acceptance that is no longer needed degrades the run instead.** A named
    source that is healthy again means the code now asserts something false, so
    it says so once, in ``stale_acceptances``, which is what forces its removal.
    Without that half the exemption outlives the outage and the source can go
    dark with nothing left to notice.
    """
    degraded = {name for name in SOURCES if _source_degraded(counters[name])}
    named = {outage.source for outage in accepted}
    stale = sorted(named - degraded)
    unaccepted = sorted(degraded - named)
    reported = dict(counters)
    reported["accepted_outages"] = sorted(degraded & named)
    reported["unaccepted_outages"] = unaccepted
    reported["stale_acceptances"] = stale

    if stale:
        logger.warning(
            "sos_raw_harvest_acceptance_stale",
            extra={
                "sources": stale,
                "issues": sorted(o.issue for o in accepted if o.source in stale),
                "detail": "the source recovered — this acceptance is now a false claim",
                # The full cleanup, because this fires ONCE: anything not on
                # this line is lost with it.
                "follow_up": [step for o in accepted if o.source in stale for step in o.follow_up],
            },
        )
    if reported["accepted_outages"]:
        logger.warning(
            "sos_raw_harvest_accepted_outage",
            extra={
                "sources": reported["accepted_outages"],
                "issues": sorted(
                    o.issue for o in accepted if o.source in reported["accepted_outages"]
                ),
                "observed": sorted(
                    o.observed for o in accepted if o.source in reported["accepted_outages"]
                ),
            },
        )
    if stale or unaccepted:
        return JobResult.degraded(reported)
    return JobResult.ok(reported)


async def _harvest_job(ctx: JobContext) -> JobResult:
    root = Path(ctx.args.root) if ctx.args.root else get_raw_root()
    return job_outcome(await harvest_raw(root, ttl_days=ctx.args.ttl_days))


def main(argv: list[str] | None = None) -> int:
    """Harvest the SOS results wires into the raw store."""
    return run_job(
        JOB_SLUG,
        _harvest_job,
        argv=argv,
        prog="python -m usa_wa_adapter_sos.raw_harvest",
        description="Fetch the biennium's SOS results into the raw file store (#304).",
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
