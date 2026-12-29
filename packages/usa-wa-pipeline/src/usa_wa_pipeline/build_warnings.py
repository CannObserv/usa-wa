"""Fail the nightly on any dbt warning (#412 PR E).

    python -m usa_wa_pipeline.build_warnings [--run-results PATH] [--tier TIER]

A dbt test at ``severity: warn`` never changes ``dbt build``'s exit code, so a warning
reached only the journal. Four warnings carry real news: ``assignments_chamber_vacancy``
(a chamber below 49/98, which ``succession-invariants`` emailed about until PR E
disabled it), a stale accepted seat overlap (#360 part A: a listed pair that no longer
overlaps, to be removed from the list), a stale distinct initial-variant pair (#383: a
listed pair the rule no longer finds live, likewise) and a stale distinct namesake (#637:
a listed fold two live entities no longer share, likewise). This stage reads the
build's ``run_results.json`` and fails on any node whose status is not ``pass`` or
``success``.

The nightly runs it right after each of its two builds (#661: ``--selector
registrar_inputs``, then ``conformed``) and **counts** it rather than aborting: a warning
is news, not a defect, so the registrar and publish still run and the run exits 1 at the
end, which is what emails the operator. Each build has its own target dir, so each call
gates one build's results. ``--tier`` names the build and picks the ledger slug
(:data:`TIER_SLUGS`): ``/health/jobs`` serves the latest run per slug, and under one slug
a clean conformed gate would hide a warned first one.

**The rollover window (#452).** From the day a biennium becomes current until WSL publishes
its sponsors, every outgoing span has closed and nothing is open, so
``assignments_chamber_vacancy`` warns every night. ``ACCEPTED_WARNINGS`` names that node and
biennium: while the built duckdb stages no sponsors for it, the warning is counted in
``accepted_warnings`` and logged ``dbt_build_accepted_warning`` rather than failing the
stage. Once sponsors stage, the entry is stale and degrades the stage until it is removed —
the #333 ``ACCEPTED_OUTAGES`` pattern.

**Informational nodes (#501 D7).** Some warns are a list, not news. The seat-occupancy MAY
tier names every pair whose outer bounds overlap — power-map's like-for-like cross-check —
and is never empty, since a succession dated only to a month, or not at all, may overlap
by the width of what is unknown. A chapter that left the RCW's or the WAC's listings (#761) is
the source's own change. An agenda whose meeting was posted and withdrawn between two nightlies
(#67) stays unknown to them. ``INFORMATIONAL_NODES`` names all three; their warns are counted in
``informational`` and logged ``dbt_build_informational_warning`` with their row counts, and
do not fail the stage. Any other status on them still does.

Exit ``0`` every node passed (or warned under an acceptance, or informationally) · ``1`` a
node warned (or any other non-clean status) · ``4`` degraded — no results file, no nodes
in it, a run that was not a ``build``, a ``--tier`` its results were not built under, or a
stale acceptance.
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from usa_wa_pipeline.conformed.spans import current_biennium

logger = get_logger(__name__)

#: Stable ledger identity (#178) of a run with no ``--tier``: a by-hand gate of one build.
JOB_SLUG = "dbt-build-warnings"

#: The nightly's two builds (#661, ``dbt/selectors.yml``) → each gate's ledger slug.
TIER_SLUGS = {
    "registrar_inputs": "dbt-build-warnings-registrar-inputs",
    "conformed": "dbt-build-warnings-conformed",
}

#: The conformed build's results (#661); the first build writes ``data/target-registrar-inputs``.
DEFAULT_RUN_RESULTS = "data/target/run_results.json"

#: The built duckdb the staged sponsors are read from (the registrar's default).
DEFAULT_DB = "data/pipeline.duckdb"

#: Statuses of a node that finished clean: ``success`` for a model, ``pass`` for a test.
CLEAN_STATUSES = frozenset({"pass", "success"})


@dataclass(frozen=True)
class AcceptedWarning:
    """A dbt node whose ``warn`` is KNOWN for one biennium: WSL has not published it.

    Covers a ``warn`` only — never an error — and only while the built duckdb stages no
    sponsors for ``biennium``. The biennium is the time box: dormant before it becomes
    current, stale once its sponsors stage.
    """

    node: str
    biennium: str
    reason: str
    issue: str
    observed: str
    #: Every chore WSL publishing unblocks. The stale signal is the only reminder, so
    #: anything not named here is lost with it (the #333 rule).
    follow_up: tuple[str, ...]


#: The warnings currently accepted. Empty is the normal state; an entry lives for one
#: rollover window and is removed when it goes stale.
ACCEPTED_WARNINGS: tuple[AcceptedWarning, ...] = ()


#: Nodes whose ``warn`` is a listing, never news (#501 correction 2): counted and
#: logged, never failing the stage. Node → why.
INFORMATIONAL_NODES: dict[str, str] = {
    "test.usa_wa_pipeline.assignments_seat_occupancy_may": (
        "the may tier lists every seat pair whose outer bounds overlap (#501 D7): "
        "power-map's cross-check, never empty; the certain tier is the gate"
    ),
    "test.usa_wa_pipeline.stg_wsl_meeting_agendas_meeting_unknown": (
        "an agenda whose meeting was posted and withdrawn between two nightlies (#67): the "
        "nightly's list never held it, so it would warn every night from then on"
    ),
    "test.usa_wa_pipeline.published_chapters_unlisted": (
        "a chapter that left its title's listing has left the code (#761): expected news of the "
        "source, counted; a loss fails the build and a doubtful departure warns"
    ),
}


def summarize(
    run_results: dict[str, Any],
    *,
    accepted: tuple[AcceptedWarning, ...] = ACCEPTED_WARNINGS,
    biennium: str | None = None,
    staged_sponsors: int | None = None,
    tier: str | None = None,
) -> JobResult:
    """Gate one ``dbt build``'s ``run_results.json``.

    ``biennium`` is the build's current biennium and ``staged_sponsors`` how many sponsors
    it staged for it (``None`` unknown): together they decide which acceptances apply
    (#452). An unknown count applies none and stales none. ``tier`` is the nightly build
    the caller means to gate (#661): results built under any other selector are degraded."""
    args = run_results.get("args", {})
    which = args.get("which")
    results = run_results.get("results", [])
    if which != "build" or not results:
        # Zero nodes, or a `dbt test` / `dbt run` left in the target dir, reads the
        # build only partly: never report that as zero warnings.
        return JobResult.degraded({"nodes": len(results), "which": which})
    if tier is not None and args.get("selector") != tier:
        # The other build's results (a target-path slip) gate the wrong nodes: the
        # conformed gate would read clean and never see #637's warns (CR 1).
        logger.warning(
            "dbt_build_tier_mismatch", extra={"tier": tier, "selector": args.get("selector")}
        )
        return JobResult.degraded(
            {"nodes": len(results), "tier": tier, "selector": args.get("selector")}
        )
    live = [a for a in accepted if a.biennium == biennium and staged_sponsors is not None]
    stale = [a for a in live if staged_sponsors]
    accepting = {a.node: a for a in live if not staged_sponsors}
    warned_accepted = sorted(
        r["unique_id"] for r in results if r["status"] == "warn" and r["unique_id"] in accepting
    )
    informational = {
        r["unique_id"]: int(r.get("failures") or 0)
        for r in results
        if r["status"] == "warn" and r["unique_id"] in INFORMATIONAL_NODES
    }
    not_clean = sorted(
        r["unique_id"]
        for r in results
        if r["status"] not in CLEAN_STATUSES
        and r["unique_id"] not in warned_accepted
        and r["unique_id"] not in informational
    )
    counters = {
        "nodes": len(results),
        "warned": sum(1 for r in results if r["status"] == "warn"),
        "not_clean": not_clean,
        "accepted_warnings": warned_accepted,
        "informational": informational,
        "stale_acceptances": [a.node for a in stale],
        "generated_at": run_results.get("metadata", {}).get("generated_at"),
    }
    if stale:
        logger.warning(
            "dbt_build_acceptance_stale",
            extra={
                "nodes": counters["stale_acceptances"],
                "issues": [a.issue for a in stale],
                "detail": f"{biennium} sponsors staged — this acceptance is now false",
                "follow_up": [step for a in stale for step in a.follow_up],
            },
        )
    if warned_accepted:
        logger.warning(
            "dbt_build_accepted_warning",
            extra={
                "nodes": warned_accepted,
                "issues": [accepting[node].issue for node in warned_accepted],
                "observed": [accepting[node].observed for node in warned_accepted],
            },
        )
    if informational:
        logger.info("dbt_build_informational_warning", extra={"nodes": informational})
    if not_clean:
        logger.error("dbt_build_not_clean", extra=counters)
        return JobResult.failed(counters, exit_code=1)
    if stale:
        return JobResult.degraded(counters)
    return JobResult.ok(counters)


def staged_sponsors(db_path: Path, biennium: str) -> int | None:
    """How many named ``stg_wsl_sponsors`` rows the built duckdb holds for ``biennium``;
    ``None`` when there is no database or no staging table — unknown, never zero. A
    name-blanked stub (#755) is no sign the listing has landed, so it is not counted."""
    if not db_path.is_file():
        return None
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        [count] = con.execute(
            "select count(*) from stg_wsl_sponsors where biennium = ? "
            "and not coalesce(stub, false)",
            [biennium],
        ).fetchone()
    except duckdb.CatalogException:
        return None
    finally:
        con.close()
    return count


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--run-results",
        default=DEFAULT_RUN_RESULTS,
        help=f"dbt run_results.json of the build to gate (default {DEFAULT_RUN_RESULTS}).",
    )
    parser.add_argument(
        "--db",
        default=None,
        help=f"Built pipeline duckdb (default: USA_WA_PIPELINE_DB, else {DEFAULT_DB}).",
    )
    _add_tier(parser)


def _add_tier(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--tier",
        choices=TIER_SLUGS,
        default=None,
        help="The nightly build gated (its dbt selector); records under its own slug.",
    )


def job_slug(argv: list[str] | None) -> str:
    """The ledger slug a run records under: its ``--tier``'s, else :data:`JOB_SLUG`.

    Read before the job's own parser, which runs inside ``run_job`` once the slug is
    fixed; an unknown tier exits 2 here, as that parser would."""
    parser = argparse.ArgumentParser(
        prog="python -m usa_wa_pipeline.build_warnings", add_help=False
    )
    _add_tier(parser)
    tier = parser.parse_known_args(argv)[0].tier
    return TIER_SLUGS[tier] if tier else JOB_SLUG


def load_run_results(path: Path) -> dict[str, Any] | None:
    """The parsed ``run_results.json``, or ``None`` when the build left none."""
    return json.loads(path.read_text()) if path.is_file() else None


async def _warnings_job(ctx: JobContext) -> JobResult:
    path = Path(ctx.args.run_results)
    run_results = load_run_results(path)
    if run_results is None:
        logger.warning("dbt_run_results_missing", extra={"path": str(path)})
        return JobResult.degraded({"run_results_missing": str(path)})
    biennium = current_biennium()
    staged = None
    if any(a.biennium == biennium for a in ACCEPTED_WARNINGS):
        # Only an acceptance in force reads the database: outside a rollover window the
        # stage stays the run_results reader it always was.
        db = ctx.args.db or os.environ.get("USA_WA_PIPELINE_DB", DEFAULT_DB)
        staged = staged_sponsors(Path(db), biennium)
    return summarize(
        run_results,
        accepted=ACCEPTED_WARNINGS,
        biennium=biennium,
        staged_sponsors=staged,
        tier=ctx.args.tier,
    )


def main(argv: list[str] | None = None) -> int:
    """Gate the nightly build's run results. Exit ``0`` clean · ``1`` warned · ``4`` unread."""
    return run_job(
        job_slug(argv),
        _warnings_job,
        argv=argv,
        prog="python -m usa_wa_pipeline.build_warnings",
        description="Fail on any dbt node that did not pass: a warning must reach the operator.",
        extra_args=_add_args,
        commit=False,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
