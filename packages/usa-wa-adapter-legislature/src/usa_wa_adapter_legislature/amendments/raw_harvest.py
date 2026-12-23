"""The nightly amendment harvest (#719), its own stage in ``scripts/pipeline-nightly.sh``.

    python -m usa_wa_adapter_legislature.amendments.raw_harvest [--root PATH]
        [--documents-history]

Runs :func:`~.passes.harvest_nightly` over the filing biennium (``USA_WA_BIENNIUM`` when
pinned), on the site's (Pacific) day: the current year's ``GetAmendments`` and the biennium's
amendment and bill (#748) document lists. Its own job and ledger slug, beside the legislation
harvest, so an amendment failure is contained and named on its own (#331).

``--documents-history`` is the operator's one-shot instead (E1, owner 12-18): every amendment
document list from 2003-04 to the biennium before the filing one that the store lacks, through
the same paced transport. It refuses while the nightly runs or is about to (#649's
:func:`pipeline_conflict`), and the nightly never runs it, so it asks no history in session.

Outcome: ``degraded`` when a fetch failed or the ``AmendmentService`` /
``LegislativeDocumentService`` binding drifted from the vendored WSDL (#563) or the check
crashed; ``failed`` when the history is refused; else ``ok``. A 0-row year is ``ok``, and so is
a document list's fault while its biennium is unpublished (no amendment yet, no such list ever
held): the rollover window, when WSL refuses the next biennium's lists.
"""

from __future__ import annotations

import argparse
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawStore, get_raw_root
from clearinghouse_domain_legislative.terms import biennium_start_year
from usa_wa_adapter_legislature.amendments.passes import documents_history, harvest_nightly
from usa_wa_adapter_legislature.committee_actions.raw_backfill import (
    DEFAULT_MARGIN_MINUTES,
    pipeline_conflict,
)
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.transport import WSLClient, binding_drift
from usa_wa_common.legislative_calendar import SITE_TZ, harvest_biennium

logger = get_logger(__name__)

JOB_SLUG = "wsl-amendments"


def _site_today() -> date:
    """Today on the site's (Pacific) calendar: the 08:00Z run is the new day's midnight."""
    return datetime.now(SITE_TZ).date()


def _now() -> datetime:
    return datetime.now(UTC)


def _previous(biennium: str) -> str:
    start = biennium_start_year(biennium) - 2
    return f"{start}-{(start + 1) % 100:02d}"


def _documents_unpublished(counters: dict[str, Any]) -> bool:
    """The night failed exactly as a biennium not yet open to ``LegislativeDocumentService``
    makes it fail (live, 2026-12-18: ``GetAllDocumentsByClass("2027-28")`` faulted while
    ``GetAmendments(2027)`` answered 0 rows): the lists' faults are the only errors, the year
    answered with no rows, and no faulted list was ever held. Read from the counters,
    never the fault's text. Once the year has an amendment or a list has landed, its fault is an
    outage. The ``Bills`` list opens first, with the first prefiled bill (#748: open on
    2026-12-22, the ``Amendments`` list still refused), so its fault beside an amendment list
    that answered is an outage too."""

    def refused(kind: str) -> bool:
        return counters.get(kind) is None and counters.get(f"{kind}_held") is False

    amendments, bills = refused("documents"), refused("bill_documents")
    return (
        amendments
        and counters.get("amendments") == 0
        and counters.get("errors") == amendments + bills
    )


def job_outcome(counters: dict[str, Any]) -> JobResult:
    """``degraded`` on a lost fetch, or a drifted or unchecked binding.

    The unpublished-biennium signature (:func:`_documents_unpublished`) is the one lost fetch
    that is ``ok``: counted in ``documents_unpublished`` and logged at WARNING. It never
    excuses drift."""
    reported = dict(counters)
    errors = counters.get("errors")
    if _documents_unpublished(counters):
        reported["documents_unpublished"] = counters.get("biennium")
        logger.warning(
            "wsl_amendments_documents_unpublished",
            extra={"biennium": counters.get("biennium"), "issue": "#719"},
        )
        errors = 0
    if errors or counters.get("wsdl_drift") or counters.get("wsdl_check_failed"):
        return JobResult.degraded(reported)
    return JobResult.ok(reported)


async def _harvest_job(ctx: JobContext) -> JobResult:
    root = Path(ctx.args.root) if ctx.args.root else get_raw_root()
    store = RawStore(root, WSL_SOURCE_SLUG)
    today = _site_today()
    biennium = harvest_biennium(today)
    amendments = WSLClient("AmendmentService")
    documents = WSLClient("LegislativeDocumentService")
    if ctx.args.documents_history:
        reason = pipeline_conflict(_now(), margin=timedelta(minutes=DEFAULT_MARGIN_MINUTES))
        if reason:
            logger.warning("wsl_amendments_history_refused", extra={"reason": reason})
            return JobResult.failed({"refused": reason})
        counters = await documents_history(store, documents, last=_previous(biennium))
    else:
        counters = await harvest_nightly(
            store, amendments, documents, biennium=biennium, today=today
        )
    # After the pulls, on the bindings they loaded: the check costs WSL no request (#563).
    try:
        counters.update(binding_drift((amendments, documents)))
    except Exception:
        logger.exception("wsl_amendments_wsdl_check_failed", extra={"issue": "#563"})
        counters["wsdl_check_failed"] = 1
    logger.info("wsl_amendments_harvest_complete", extra={"counters": counters})
    return job_outcome(counters)


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")
    parser.add_argument(
        "--documents-history",
        action="store_true",
        help="Operator one-shot: fetch the missing amendment document lists from 2003-04 to "
        "the biennium before the filing one, instead of the nightly.",
    )


def main(argv: list[str] | None = None) -> int:
    """Harvest the current year's WSL amendments into the raw store."""
    return run_job(
        JOB_SLUG,
        _harvest_job,
        argv=argv,
        prog="python -m usa_wa_adapter_legislature.amendments.raw_harvest",
        description="Fetch the current year's WSL amendments and the biennium's amendment "
        "and bill document lists into the raw store (#719, #748).",
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
