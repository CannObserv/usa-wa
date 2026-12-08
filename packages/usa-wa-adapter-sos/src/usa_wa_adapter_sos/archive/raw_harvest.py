"""Results-archive raw harvest (#638): the 1910–2006 SOS workbook into the raw store.

    python -m usa_wa_adapter_sos.archive.raw_harvest [--dry-run] [--root PATH]

Phase A of the archive ingest (#585 audit, § Recommendation 3): one resource,
``sos-results-archive:workbook``, under its own slug ``usa_wa_sos_results_archive``. Phase B
(#140) parses its House generals into ``stg_sos_archive_house`` (:mod:`.house`). The harvest's
own published change is the attestation: ``stg_raw_fetches`` discovers sources from the raw
root, so the next nightly after a real run publishes one row for the workbook (its sha256,
fetch time and URL).

**On demand, not nightly.** The archive is closed: a 1910–2006 file the SOS uploaded once
(2026-04). A real run is started by hand: one landing GET, one workbook GET.

**The monthly re-check** is this module run ``--dry-run`` by
``usa-wa-sos-results-archive-recheck.timer``, and it is **conditional**: the stored
validators (``etag``, ``last_modified``, kept in the run manifest's entry, since
``latest.json`` keeps only the sha) go out as ``If-None-Match`` / ``If-Modified-Since``. A
quiet month is two requests and a 304. The workbook is downloaded again only when the href
moved (the stored validators belong to the old URL) or no validator was stored (a full
download, never an error).

A dry run reports a **change** and exits ``4``, so the timer alerts:

- ``never_archived`` — no baseline yet; the workbook is not fetched.
- ``moved`` — the landing page links a different href; the real run re-records the citation.
- ``new_edition`` — the bytes differ from the archived ones.
- ``validators_changed`` — same bytes, new validators. Re-run for real, or every month would
  re-download on stale validators and never see a 304.

On a real run a change is what gets archived, so it exits ``0``. Either kind exits ``4`` on an
operator condition: ``unlocatable`` (the landing page links no ``.xlsx``, or several) or
``unreadable`` (the body is no workbook: never archived). An outage raises and writes nothing:
exit ``1``.

**Why not** :func:`~clearinghouse_core.rawstore.record_fetch`: as for the roster PDF, it
flattens every condition into an ``err`` entry and cannot skip the write for a dry run, and
it has no conditional request.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawStore, get_raw_root
from usa_wa_adapter_sos.archive.resources import ARCHIVE_RESOURCE_ID
from usa_wa_adapter_sos.archive.transport import ArchiveClient, WorkbookFetch, WorkbookUnlocatable
from usa_wa_adapter_sos.coverage import SOS_RESULTS_ARCHIVE_SOURCE_SLUG
from usa_wa_adapter_sos.results.workbook import WorkbookUnreadable, sheet_names

logger = get_logger(__name__)

#: Stable ledger identity (#178); separate from ``sos-raw-harvest``'s counters.
JOB_SLUG = "sos-results-archive-harvest"


@dataclass(frozen=True)
class ArchiveHarvestSummary:
    """What one run did. ``changes`` compares the fetch with the archived baseline;
    ``recorded`` says a real run wrote a manifest entry; ``error`` names an operator
    condition. The ledger keeps it as the run's counters."""

    dry_run: bool
    url: str | None = None
    sha256: str | None = None
    baseline_sha256: str | None = None
    conditional: bool = False
    not_modified: bool = False
    changes: tuple[str, ...] = ()
    recorded: bool = False
    error: str | None = None

    @property
    def degraded(self) -> bool:
        """An operator condition, or news a dry run cannot act on."""
        return self.error is not None or (self.dry_run and bool(self.changes))


def baseline(store: RawStore) -> dict[str, Any] | None:
    """The archived workbook's manifest entry (with its validators), or ``None``.

    ``latest.json`` names the newest ok fetch by run id; its manifest holds the entry."""
    latest = store.latest().get(ARCHIVE_RESOURCE_ID)
    if latest is None:
        return None
    manifest = json.loads((store.runs_dir / f"{latest['run_id']}.json").read_text())
    for entry in manifest["entries"]:
        if entry["resource_id"] == ARCHIVE_RESOURCE_ID and entry["sha256"] == latest["sha256"]:
            return entry
    raise LookupError(f"latest.json names {latest['run_id']}, whose manifest lacks the entry")


def _changes(
    base: dict[str, Any] | None, url: str, sha: str, fetched: WorkbookFetch
) -> tuple[str, ...]:
    if base is None:
        return ("never_archived",)
    found = tuple(
        name
        for name, changed in (("moved", base["url"] != url), ("new_edition", base["sha256"] != sha))
        if changed
    )
    stored = (base.get("etag"), base.get("last_modified"))
    if not found and any(stored) and stored != (fetched.etag, fetched.last_modified):
        return ("validators_changed",)
    return found


async def harvest_archive(
    root: Path | str, *, dry_run: bool = False, client: Any | None = None
) -> ArchiveHarvestSummary:
    """Archive the workbook, or (``dry_run``) compare it with the archived one."""
    store = RawStore(root, SOS_RESULTS_ARCHIVE_SOURCE_SLUG)
    base = baseline(store)
    async with client or ArchiveClient() as http:
        try:
            url = await http.resolve_workbook_url()
        except WorkbookUnlocatable as exc:
            logger.warning("sos_results_archive_unlocatable", extra={"hrefs": list(exc.hrefs)})
            return ArchiveHarvestSummary(dry_run=dry_run, error="unlocatable")
        if base is None and dry_run:
            logger.warning("sos_results_archive_never_archived", extra={"url": url})
            return ArchiveHarvestSummary(dry_run=True, url=url, changes=("never_archived",))
        conditional = (
            base is not None
            and base["url"] == url
            and bool(base.get("etag") or base.get("last_modified"))
        )
        if conditional:
            fetched = await http.fetch_workbook(
                url, etag=base.get("etag"), last_modified=base.get("last_modified")
            )
        else:
            fetched = await http.fetch_workbook(url)
    base_sha = base["sha256"] if base else None
    if fetched.not_modified:
        logger.info("sos_results_archive_not_modified", extra={"url": url, "dry_run": dry_run})
        return ArchiveHarvestSummary(
            dry_run=dry_run,
            url=url,
            sha256=base_sha,
            baseline_sha256=base_sha,
            conditional=True,
            not_modified=True,
        )
    wire = fetched.wire or b""
    try:
        sheets = sheet_names(wire)
    except WorkbookUnreadable as exc:
        logger.warning("sos_results_archive_unreadable", extra={"url": url, "detail": str(exc)})
        return ArchiveHarvestSummary(dry_run=dry_run, url=url, error="unreadable")
    sha = hashlib.sha256(wire).hexdigest()
    changes = _changes(base, url, sha, fetched)
    recorded = False
    if not dry_run:
        _record(store, url, wire, fetched, sheets)
        recorded = True
    summary = ArchiveHarvestSummary(
        dry_run=dry_run,
        url=url,
        sha256=sha,
        baseline_sha256=base_sha,
        conditional=conditional,
        changes=changes,
        recorded=recorded,
    )
    logger.info(
        "sos_results_archive_harvest_complete",
        extra={
            "url": url,
            "sha256": sha,
            "changes": list(changes),
            "dry_run": dry_run,
            "conditional": conditional,
            "store": str(store.source_dir.resolve()),
        },
    )
    return summary


def _record(
    store: RawStore, url: str, wire: bytes, fetched: WorkbookFetch, sheets: list[str]
) -> None:
    """One manifest entry: the resolved href as the citation URL (stable across a redirect,
    so a re-check compares like with like), the validators the re-check will send, and the
    sheet list the integrity check read."""
    run = store.open_run()
    try:
        run.record(
            ARCHIVE_RESOURCE_ID,
            wire,
            url=url,
            content_type=fetched.content_type,
            extra={"etag": fetched.etag, "last_modified": fetched.last_modified, "sheets": sheets},
        )
    finally:
        run.close()


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")


async def _harvest_job(ctx: JobContext) -> JobResult:
    root = Path(ctx.args.root) if ctx.args.root else get_raw_root()
    summary = await harvest_archive(root, dry_run=ctx.dry_run, client=ArchiveClient())
    return JobResult.degraded(summary) if summary.degraded else JobResult.ok(summary)


def main(argv: list[str] | None = None) -> int:
    """Archive the SOS results archive workbook into the raw store.

    Exit ``0`` archived, unchanged or not modified · ``1`` failed (an outage) · ``2`` config ·
    ``4`` (:data:`~clearinghouse_core.job.EXIT_DEGRADED`) the workbook can't be located or
    read, or (``--dry-run``) it changed or was never archived.
    """
    return run_job(
        JOB_SLUG,
        _harvest_job,
        argv=argv,
        prog="python -m usa_wa_adapter_sos.archive.raw_harvest",
        description="Archive the SOS 1910-2006 results workbook into the raw store (#638).",
        extra_args=_add_args,
        dry_run_help="conditional re-check: fetch and compare with the archive, write nothing",
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
