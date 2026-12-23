"""The text store's receipt, kept for the build (#748, spec § The receipt).

    python -m usa_wa_pipeline.text_receipt [--db PATH]

A version of a document is published only once its bytes are confirmed in the text bucket,
and only the nightly backup can ask the bucket: it writes what it confirmed to
``<USA_WA_RECEIPTS_DIR>/text.json`` (:mod:`clearinghouse_core.receipt`). The build never reads
that file. This step, which runs before it, copies a good receipt to ``text-receipt.json``
beside the pipeline duckdb, and ``stg_bill_text_versions`` reads the copy.

**A bad receipt never empties the dataset.** The publisher refuses *every* dataset when one
falls below its floor. So a receipt that is missing or unreadable, or that no longer confirms
something the copy does, is refused, the copy stays in use, and the step exits ``4``: the
nightly counts it, publishes, and reports the night degraded. Nothing in the bucket is ever
deleted, so a lost confirmation means a receipt that knows less, never a bucket that holds less.
To accept one for good, delete the copy: the next run keeps whatever receipt is there.

**It also checks that every run can be read.** With one damaged or gone from this host, the
build keeps the versions that run gave (:mod:`usa_wa_pipeline.staging.bill_text`), and only
this step would say so. It names them in ``unread_runs`` and exits ``4``. Repair: docs/RECOVERY.md.

Exit ``0`` a new receipt is in use and the history is whole · ``4`` either is not so.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.receipt import (
    TEXT_RECEIPT,
    BadReceipt,
    StoreReceipt,
    get_receipts_dir,
    read_receipt,
    write_receipt,
)
from clearinghouse_core.textstore import TextStore, get_text_root
from usa_wa_adapter_legislature.bill_text.coverage import BILL_TEXT_SOURCE_SLUG
from usa_wa_pipeline.publish import pipeline_db_path
from usa_wa_pipeline.staging.bill_text import unread_runs

logger = get_logger(__name__)

#: Stable ledger identity (#178).
JOB_SLUG = "text-receipt"

_KEPT_NAME = "text-receipt.json"


def kept_path(db: str | Path | None = None) -> Path:
    """The pipeline's copy: beside the duckdb it is built into, so a scratch build has its own."""
    return pipeline_db_path(db).parent / _KEPT_NAME


def _read(path: Path) -> tuple[StoreReceipt | None, str | None]:
    """The receipt at ``path``, or ``None`` and why not."""
    try:
        return read_receipt(path), None
    except FileNotFoundError:
        return None, f"{path}: no receipt there"
    except BadReceipt as exc:
        return None, str(exc)


def kept_receipt() -> StoreReceipt | None:
    """The copy the build reads. ``None`` when there is none to read: nothing is confirmed."""
    kept, why = _read(kept_path())
    if kept is None:
        logger.warning("text_receipt_none_kept", extra={"reason": why})
    return kept


def _lost(held: StoreReceipt, new: StoreReceipt) -> str | None:
    """The first thing ``held`` confirms and ``new`` doesn't, or ``None``. By run, never by the
    receipt's own total, which can rise while a run drops out."""
    for source, runs in held.runs.items():
        for run_id, missing in runs.items():
            now = new.runs.get(source, {}).get(run_id)
            if now is None:
                return f"no longer confirms run {source}/{run_id}"
            if gone := set(now) - set(missing):
                return f"no longer confirms {len(gone)} objects of run {source}/{run_id}"
    return None


def adopt(published: Path, kept: Path) -> JobResult:
    """Copy the receipt at ``published`` over ``kept``, unless it knows less."""
    new, refused = _read(published)
    had_copy = kept.exists()
    held, unreadable = _read(kept)
    if new is not None and held is not None and (lost := _lost(held, new)):
        new, refused = None, f"{published}: {lost}"
    if new is not None:
        write_receipt(kept, new)
    using = new or held
    counters: dict[str, Any] = {
        "using": "new" if new is not None else "copy" if held is not None else "none",
        "bucket": using.bucket if using else None,
        "written_at": using.written_at if using else None,
        "objects": using.objects if using else 0,
        "runs": sum(map(len, using.runs.values())) if using else 0,
    }
    if had_copy and held is None:
        counters["copy_unreadable"] = unreadable
    if refused is None:
        return JobResult.ok(counters)
    logger.warning("text_receipt_refused", extra={"reason": refused})
    return JobResult.degraded({**counters, "refused": refused})


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--db",
        default=None,
        help="Pipeline duckdb the copy sits beside (default USA_WA_PIPELINE_DB).",
    )


async def _receipt_job(ctx: JobContext) -> JobResult:
    kept = kept_path(ctx.args.db)
    result = adopt(get_receipts_dir() / TEXT_RECEIPT, kept)
    store = TextStore(get_text_root(), BILL_TEXT_SOURCE_SLUG)
    if unread := unread_runs(store, _read(kept)[0]):
        return JobResult.degraded({**result.counters, "unread_runs": unread})
    return result


def main(argv: list[str] | None = None) -> int:
    """Keep the newest good receipt. Exit ``0`` it is new and every run can be read · ``4``
    the last one stands (``refused``), or a run can't be read (``unread_runs``)."""
    return run_job(
        JOB_SLUG,
        _receipt_job,
        argv=argv,
        prog="python -m usa_wa_pipeline.text_receipt",
        description="Keep the last good receipt of the text bucket for the build to read (#748).",
        extra_args=_add_args,
        needs_db=False,
        ledger=True,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
