"""The nightly legislation harvest (#28), its own stage in ``scripts/pipeline-nightly.sh``.

    python -m usa_wa_adapter_legislature.legislation.raw_harvest [--root PATH]

Runs :func:`~.passes.harvest_nightly` over the filing biennium (``USA_WA_BIENNIUM`` when
pinned), on the site's (Pacific) day: the 08:00Z run is the new day's midnight. Its own job
and ledger slug, beside the WSL roster harvest rather than inside it, so a legislation failure
is contained and named on its own (#331), and the roster harvest's acceptance rules (#452)
stay its own.

Outcome: ``degraded`` when a fetch failed, when the night landed nothing at all, or when the
``LegislationService`` binding drifted from the vendored WSDL (#563) or the check crashed;
else ``ok``. An unchanged night (the interim) is ``ok``.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime
from pathlib import Path
from typing import Any

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawStore, get_raw_root
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.legislation.passes import harvest_nightly
from usa_wa_adapter_legislature.transport import WSLClient, binding_drift
from usa_wa_common.legislative_calendar import SITE_TZ, harvest_biennium

logger = get_logger(__name__)

JOB_SLUG = "wsl-legislation"


def _site_today() -> date:
    """Today on the site's (Pacific) calendar, the day the cosponsor window counts in."""
    return datetime.now(SITE_TZ).date()


def job_outcome(counters: dict[str, Any]) -> JobResult:
    """``degraded`` on a lost fetch, an empty night, or a drifted or unchecked binding."""
    landed_nothing = not counters.get("fetched") and not counters.get("unchanged")
    if (
        counters.get("errors")
        or landed_nothing
        or counters.get("wsdl_drift")
        or counters.get("wsdl_check_failed")
    ):
        return JobResult.degraded(counters)
    return JobResult.ok(counters)


async def _harvest_job(ctx: JobContext) -> JobResult:
    root = Path(ctx.args.root) if ctx.args.root else get_raw_root()
    store = RawStore(root, WSL_SOURCE_SLUG)
    today = _site_today()
    client = WSLClient("LegislationService")
    counters = await harvest_nightly(store, client, biennium=harvest_biennium(today), today=today)
    # After the pulls, on the binding they loaded: the check costs WSL no request (#563).
    try:
        counters.update(binding_drift((client,)))
    except Exception:
        logger.exception("wsl_legislation_wsdl_check_failed", extra={"issue": "#563"})
        counters["wsdl_check_failed"] = 1
    logger.info("wsl_legislation_harvest_complete", extra={"counters": counters})
    return job_outcome(counters)


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")


def main(argv: list[str] | None = None) -> int:
    """Harvest the filing biennium's legislation into the raw store."""
    return run_job(
        JOB_SLUG,
        _harvest_job,
        argv=argv,
        prog="python -m usa_wa_adapter_legislature.legislation.raw_harvest",
        description="Fetch the filing biennium's WSL legislation into the raw store (#28).",
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
