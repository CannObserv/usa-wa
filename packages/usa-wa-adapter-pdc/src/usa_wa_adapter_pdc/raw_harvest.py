"""PDC raw-tier harvest (#304): winner-cohort wires into the file store.

    python -m usa_wa_adapter_pdc.raw_harvest [--root PATH] [--ttl-days N]

The file-store successor to ``usa_wa_adapter_pdc.archive_refresh`` (deleted in
#412 PR F), feeding the #302 pipeline: the same winner cohorts (both House generals + the three
Senate cohorts a biennium's membership is decided by, #121), fetched through
the same :class:`~usa_wa_adapter_pdc.transport.PDCClient`, written as pristine
wires to ``raw/usa_wa_pdc/`` under the same resource ids the Postgres archive
used — one vocabulary across both stores for #306's staging models. Per-cohort
failures are contained as ``err`` manifest entries (the SAVEPOINT analog).
``--ttl-days`` skips resources with a fresh ``latest.json`` entry; the default 0
forces the daily wire, as the archive refresh did.

**Early capture (#135).** From the day after the NEXT biennium's seating
general (``start + 1``), its House and Senate cohorts are fetched too, so the
November winners land when PDC marks them rather than at the Jan 1 rollover.
Raw capture only: ``match_pdc_wsl`` pairs a cohort with the sponsors of the
biennium it seats, which has none until the rollover.

**Only a held general (#715).** Each House and Senate year is fetched only once
held (``held_election_years``), the lookahead's rule: SODA answers the odd-year general
with an empty cohort until then, a request a night that could land nothing.
"""

from __future__ import annotations

import argparse
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from clearinghouse_core.job import JobContext, JobFailure, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawStore, get_raw_root, record_fetch
from usa_wa_adapter_pdc.coverage import PDC_SOURCE_SLUG
from usa_wa_adapter_pdc.resources import (
    HOUSE_WINNERS_RESOURCE_PREFIX,
    SENATE_WINNERS_RESOURCE_PREFIX,
)
from usa_wa_adapter_pdc.transport import PDCClient
from usa_wa_common.elections import (
    election_years_for_biennium,
    held_election_years,
    lookahead_election_year,
    senate_election_years_for_biennium,
)
from usa_wa_common.legislative_calendar import harvest_biennium

logger = get_logger(__name__)

#: Stable ledger identity (#178); distinct from ``pdc-archive-refresh`` (Postgres tier).
JOB_SLUG = "pdc-raw-harvest"

SOURCE_SLUG = PDC_SOURCE_SLUG


async def harvest_raw(
    root: Path | str,
    *,
    biennium: str | None = None,
    pdc_client: Any | None = None,
    ttl_days: float = 0.0,
    today: date | None = None,
) -> dict[str, int]:
    """Fetch the biennium's winner cohorts into the raw store. Returns counters.

    Plus the next biennium's seating cohorts once that election is held (#135): ``today``
    decides both, and defaults to the UTC date."""
    if biennium is None:
        # The filing biennium (#597): 2027-28 from 2026-12-07, Pacific.
        biennium = harvest_biennium(today)
    today = today or datetime.now(UTC).date()
    client = pdc_client or PDCClient()
    store = RawStore(root, SOURCE_SLUG)
    run = store.open_run()
    counters = {"fetched": 0, "unchanged": 0, "skipped_fresh": 0, "errors": 0}

    lookahead = lookahead_election_year(biennium, today=today)
    early = [lookahead] if lookahead is not None else []
    # an odd-year general SODA answers empty until it is held (#715)
    house_era = election_years_for_biennium(biennium)
    senate_era = senate_election_years_for_biennium(biennium)
    house_years = [*held_election_years(house_era, today=today), *early]
    senate_years = [*held_election_years(senate_era, today=today), *early]
    pending_years = sorted({*house_era, *senate_era} - {*house_years, *senate_years})
    plan: list[tuple[str, str, Any]] = [
        (f"{HOUSE_WINNERS_RESOURCE_PREFIX}{y}", "house", y) for y in house_years
    ] + [(f"{SENATE_WINNERS_RESOURCE_PREFIX}{y}", "senate", y) for y in senate_years]
    # from the client actually fetching when it can say (CR 45): a mirror or
    # test host must not record a URL that was never requested
    url_source = client if hasattr(client, "winners_url") else PDCClient()
    winners_url = url_source.winners_url()
    try:
        try:
            for resource_id, chamber, year in plan:
                params = (
                    PDCClient.house_winners_params(year)
                    if chamber == "house"
                    else PDCClient.senate_winners_params(year)
                )
                await record_fetch(
                    run,
                    store,
                    resource_id,
                    # the real, replayable request (#54 provenance) — not a pseudo-URL
                    f"{winners_url}?{urlencode(params)}",
                    lambda c=chamber, y=year: (
                        client.fetch_house_winners(y)
                        if c == "house"
                        else client.fetch_senate_winners(y)
                    ),
                    counters,
                    ttl_days,
                    log_event="pdc_raw_harvest_cohort_failed",
                )
        finally:
            run.close()
    except Exception as exc:
        # The alert must still say how far the run got (#331) — outside the
        # finally, so a failed manifest write is wrapped too (CR 1).
        raise JobFailure(counters) from exc
    logger.info(
        "pdc_raw_harvest_complete",
        extra={
            "biennium": biennium,
            "lookahead_year": lookahead,
            # what was asked for, per chamber, and what waits for its November (#715 CR 1)
            "house_years": house_years,
            "senate_years": senate_years,
            "pending_years": pending_years,
            **counters,
        },
    )
    return counters


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")
    parser.add_argument(
        "--ttl-days",
        type=float,
        default=0.0,
        help="Skip resources fetched ok within N days (0 = always fetch, the daily default).",
    )


def job_outcome(counters: dict[str, int]) -> JobResult:
    """Degraded when the source landed nothing, or when every attempted fetch
    failed — a whole-source outage must alert even when TTL skips mask it."""
    landed_nothing = counters["fetched"] == 0 and counters["skipped_fresh"] == 0
    every_attempt_failed = counters["errors"] > 0 and counters["fetched"] == 0
    if landed_nothing or every_attempt_failed:
        return JobResult.degraded(counters)
    return JobResult.ok(counters)


async def _harvest_job(ctx: JobContext) -> JobResult:
    root = Path(ctx.args.root) if ctx.args.root else get_raw_root()
    return job_outcome(await harvest_raw(root, ttl_days=ctx.args.ttl_days))


def main(argv: list[str] | None = None) -> int:
    """Harvest PDC winner wires into the raw store. Exit ``0`` ok · ``4`` whole-source outage."""
    return run_job(
        JOB_SLUG,
        _harvest_job,
        argv=argv,
        prog="python -m usa_wa_adapter_pdc.raw_harvest",
        description="Fetch the biennium's PDC winner cohorts into the raw file store (#304).",
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
