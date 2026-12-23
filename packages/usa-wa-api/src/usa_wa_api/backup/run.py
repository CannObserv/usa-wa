"""The nightly backup to GCS (#434): the database dump, the raw store and the text store,
create-only.

Run by ``deploy/usa-wa-backup.service``, after the 08:00 pipeline, as its own
dynamic user with no capabilities and no database credential; docs/RECOVERY.md
explains the sandbox and the runbook. Built on CannObserv/watcher's
``src/ops/backup.py``.

One run, three independent parts, after a bucket preflight that fails before
anything costs a ``pg_dump`` of production:

1. **The database** (:mod:`usa_wa_api.backup.dump`) — dumped, verified, shipped as
   ``db/<host>/<YYYYMMDDTHHMMSSZ>.dump`` with its schema version and the registry's
   row counts as metadata.
2. **The raw store** (:mod:`usa_wa_api.backup.raw_mirror`) — whatever the bucket
   does not list yet, under ``raw/``.
3. **The text store** (:mod:`usa_wa_api.backup.text_upload`, #748) — to its own bucket,
   under ``text/``, with a receipt on this host of what is confirmed there. Last, and in
   a time budget: what is left waits for the next night and is not a failure. Skipped with
   a warning when ``USA_WA_TEXT_BUCKET`` is not set.

A failure in one does not cost the night the others; any one fails the run
(exit 1, the ``OnFailure=`` email). A missing bucket name or a misplaced key is a
configuration error (exit 2) that ships nothing. ``--dry-run`` dumps, verifies and
hashes everything but uploads nothing — the rehearsal for a new host or a changed
sandbox.

Every run but a dry one then checks in to its dead-man monitor
(:mod:`usa_wa_api.backup.checkin`, #455): ``ok`` with the night's summary, ``alert``
with what failed. The email reports a run that failed; the monitor, one that never
ran.

    python -m usa_wa_api.backup.run [--database usa_wa] [--dry-run]
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from google.cloud import storage

from clearinghouse_core.job import EXIT_CONFIG, JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import get_raw_root
from clearinghouse_core.receipt import get_receipts_dir
from clearinghouse_core.runs import OUTCOME_OK
from clearinghouse_core.textstore import get_text_root
from usa_wa_api.backup.checkin import post_checkin
from usa_wa_api.backup.dump import Runner, dump_key, dump_metadata, take_dump
from usa_wa_api.backup.gcs import (
    BUCKET_ENV,
    PREFIX_ENV,
    TEXT_BUCKET_ENV,
    BackupError,
    create_object,
    iso,
    misplaced_key,
    preflight,
)
from usa_wa_api.backup.raw_mirror import mirror
from usa_wa_api.backup.text_upload import upload_text

logger = get_logger(__name__)

#: Stable ledger identity (#178). Named in the summary line; no ledger row is written —
#: the job holds no database credential that could write one.
JOB_SLUG = "backup"
DEFAULT_DATABASE = "usa_wa"
#: The text part's own time (#748).
TEXT_BUDGET_SECONDS = 30 * 60
#: And how far into the run it may go on, whatever the first two parts took: the unit is
#: killed at an hour, and a killed run never checks in for the dump it shipped.
TEXT_STOP_SECONDS = 45 * 60
#: The text store's receipt, in the receipts directory.
TEXT_RECEIPT = "text.json"
#: How many unshippable files a failure names before it counts the rest.
_NAMED = 3


#: How the job runs pg_dump, pg_restore and psql. A seam for the tests, read at call
#: time — never ``subprocess.run`` itself, which the harness's own git call shares.
run_command: Runner = subprocess.run


def make_client() -> Any:
    """The GCS client, from ``GOOGLE_APPLICATION_CREDENTIALS``. A seam for the tests."""
    return storage.Client()


@dataclass(frozen=True)
class TextTarget:
    """Where the text store is, where it goes, and where its receipt is written."""

    bucket: str
    root: Path
    receipt: Path


def _record(failures: list[str], part: str, exc: BaseException) -> None:
    """One line for the email; and for anything but a :class:`BackupError` — a
    programming error, an SDK surprise — the traceback in the journal too."""
    if not isinstance(exc, BackupError):
        logger.exception("backup_unexpected_error", extra={"part": part})
    failures.append(f"{part}: {_describe(exc)}")


def _describe(exc: BaseException) -> str:
    """One line for any failure: a revoked key surfaces from google.auth as a
    ``RefreshError``, a transport fault as a ``TransportError`` — neither a
    ``BackupError``, and the email must still name it."""
    return str(exc) if isinstance(exc, BackupError) else f"{type(exc).__name__}: {exc}"


def _ship_dump(
    *,
    client: Any,
    bucket: str,
    prefix: str,
    database: str,
    workdir: Path,
    runner: Runner,
    host: str,
    now: Callable[[], datetime],
    dry_run: bool,
) -> dict[str, Any]:
    dump = take_dump(database, workdir, runner=runner, now=now)
    key = dump_key(prefix, dump.dumped_at)
    outcome = (
        "dry-run"
        if dry_run
        else create_object(
            client,
            bucket,
            key,
            dump.path,
            sha256=dump.sha256,
            metadata=dump_metadata(dump, host=host),
        )
    )
    return {
        "outcome": outcome,
        "object": f"gs://{bucket}/{key}",
        "dumped_at": iso(dump.dumped_at),
        "size_bytes": dump.size_bytes,
        "sha256": dump.sha256,
        "alembic_head": dump.alembic_head,
        "registry_rows": dump.registry_rows,
    }


def _mirror_raw(
    *, client: Any, bucket: str, raw_root: Path, host: str, dry_run: bool, failures: list[str]
) -> dict[str, Any]:
    if not raw_root.is_dir():
        failures.append(f"raw: no raw store at {raw_root}")
        return {}
    result = mirror(client, bucket, raw_root, host=host, dry_run=dry_run)
    if not result.local:
        failures.append(f"raw: the store at {raw_root} holds nothing")
    if result.mismatched:
        failures.append(
            f"raw: {len(result.mismatched)} object(s) no longer hash to their names, "
            f"not shipped: {_name_some(result.mismatched)} — run the integrity sweep"
        )
    if result.unrecognized:
        failures.append(
            f"raw: {len(result.unrecognized)} file(s) outside the mirrored layout, not "
            f"shipped: {_name_some(result.unrecognized)} — teach "
            "usa_wa_api.backup.raw_mirror the layout, or move them out of the store"
        )
    return {
        **asdict(result),
        "mismatched": len(result.mismatched),
        "unrecognized": len(result.unrecognized),
    }


def _upload_text(
    *,
    client: Any,
    text: TextTarget,
    workdir: Path,
    host: str,
    out_of_time: Callable[[], bool],
    dry_run: bool,
    failures: list[str],
) -> dict[str, Any]:
    if not text.root.is_dir():
        failures.append(f"text: no text store at {text.root}")
        return {}
    preflight(client, text.bucket)
    result = upload_text(
        client,
        text.bucket,
        text.root,
        receipt_path=text.receipt,
        workdir=workdir,
        host=host,
        out_of_time=out_of_time,
        dry_run=dry_run,
    )
    if result.stopped_by:
        failures.append(f"text: the upload stopped: {result.stopped_by}")
    if not result.local:
        failures.append(f"text: the store at {text.root} holds nothing")
    if result.refused:
        failures.append(
            f"text: {len(result.refused)} file(s) damaged or missing here: "
            f"{_name_some(result.refused)} — repair: docs/RECOVERY.md, The text store"
        )
    if result.unrecognized:
        failures.append(
            f"text: {len(result.unrecognized)} file(s) outside the mirrored layout, not "
            f"shipped: {_name_some(result.unrecognized)}"
        )
    if result.receipt_error:
        failures.append(f"text: the receipt was not written: {result.receipt_error}")
    sent = result.uploaded or result.unchanged or result.planned
    if result.left and not sent and not result.stopped_by:
        failures.append(f"text: no time left to ship any of the {result.left} file(s) waiting")
    return {
        **asdict(result),
        "refused": len(result.refused),
        "unrecognized": len(result.unrecognized),
    }


def _name_some(paths: list[str]) -> str:
    """The first few of ``paths``, and a count of the rest."""
    named = ", ".join(paths[:_NAMED])
    return f"{named} and {len(paths) - _NAMED} more" if len(paths) > _NAMED else named


def run_backup(
    *,
    client: Any,
    bucket: str,
    prefix: str,
    database: str,
    raw_root: Path,
    workdir: Path,
    runner: Runner,
    host: str,
    text: TextTarget | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    clock: Callable[[], float] = time.monotonic,
    dry_run: bool = False,
) -> dict[str, Any]:
    """One run. Raises :class:`BackupError` only when the bucket preflight fails;
    otherwise returns counters whose ``failures`` list says what did not ship."""
    started = clock()
    preflight(client, bucket)
    failures: list[str] = []
    counters: dict[str, Any] = {"bucket": bucket, "source_host": host, "dry_run": dry_run}
    try:
        counters["db"] = _ship_dump(
            client=client,
            bucket=bucket,
            prefix=prefix,
            database=database,
            workdir=workdir,
            runner=runner,
            host=host,
            now=now,
            dry_run=dry_run,
        )
    except Exception as exc:
        _record(failures, "db", exc)
    try:
        counters["raw"] = _mirror_raw(
            client=client,
            bucket=bucket,
            raw_root=raw_root,
            host=host,
            dry_run=dry_run,
            failures=failures,
        )
    except Exception as exc:
        _record(failures, "raw", exc)
    if text is None:
        logger.warning("backup_text_unconfigured", extra={"missing": TEXT_BUCKET_ENV})
        counters["text"] = {"skipped": f"{TEXT_BUCKET_ENV} not set"}
    else:
        deadline = min(clock() + TEXT_BUDGET_SECONDS, started + TEXT_STOP_SECONDS)
        try:
            counters["text"] = _upload_text(
                client=client,
                text=text,
                workdir=workdir,
                host=host,
                out_of_time=lambda: clock() >= deadline,
                dry_run=dry_run,
                failures=failures,
            )
        except Exception as exc:
            _record(failures, "text", exc)
    counters["failures"] = failures
    return counters


async def _handler(ctx: JobContext) -> JobResult:
    """The run, then its check-in — on every path out, a raised one included."""
    host = socket.gethostname()
    try:
        result = _backup(ctx, host)
    except Exception as exc:
        _check_in(ctx, host, JobResult.failed({"error": _describe(exc)}))
        raise
    _check_in(ctx, host, result)
    return result


def _check_in(ctx: JobContext, host: str, result: JobResult) -> None:
    """Report the run to the dead-man monitor. A dry run reports nothing: an ``ok``
    from a rehearsal would tell the monitor the night's backup is in the bucket."""
    if ctx.dry_run:
        return
    if result.outcome != OUTCOME_OK:
        counters = result.counters
        error = counters.get("error") or "; ".join(counters.get("failures", []))
        post_checkin(
            "alert",
            {"source_host": host, "outcome": "failed", "error": error},
            environ=os.environ,
        )
        return
    db, raw, text = (result.counters[part] for part in ("db", "raw", "text"))
    post_checkin(
        "ok",
        {
            "source_host": host,
            "outcome": "ok",
            "object": db["object"],
            "dumped_at": db["dumped_at"],
            "size_bytes": db["size_bytes"],
            "alembic_head": db["alembic_head"],
            "raw_uploaded": raw["uploaded"],
            "raw_local": raw["local"],
            **(
                {}
                if "skipped" in text
                else {f"text_{name}": text[name] for name in ("uploaded", "local", "left")}
            ),
        },
        environ=os.environ,
    )


def _backup(ctx: JobContext, host: str) -> JobResult:
    environ = os.environ
    bucket = environ.get(BUCKET_ENV, "").strip()
    if not bucket:
        # No default bucket: guessing one is how bytes land where nobody reads.
        logger.error("backup_config_error", extra={"error": f"{BUCKET_ENV} not set"})
        return JobResult.failed({"error": f"{BUCKET_ENV} not set"}, exit_code=EXIT_CONFIG)
    if misplaced := misplaced_key(environ):
        logger.error("backup_config_error", extra={"error": misplaced})
        return JobResult.failed({"error": misplaced}, exit_code=EXIT_CONFIG)
    prefix = environ.get(PREFIX_ENV, "").strip() or host
    text_bucket = environ.get(TEXT_BUCKET_ENV, "").strip()
    try:
        # Built first, so a missing or unreadable key fails before the dump.
        client = make_client()
    except Exception as exc:  # google.auth raises its own hierarchy
        logger.error("backup_failed", extra={"error": _describe(exc)})
        return JobResult.failed({"error": _describe(exc)})
    with tempfile.TemporaryDirectory(prefix="usa-wa-backup-") as work:
        try:
            counters = run_backup(
                client=client,
                bucket=bucket,
                prefix=prefix,
                database=ctx.args.database,
                raw_root=get_raw_root(),
                workdir=Path(work),
                runner=run_command,
                host=host,
                text=(
                    TextTarget(text_bucket, get_text_root(), get_receipts_dir() / TEXT_RECEIPT)
                    if text_bucket
                    else None
                ),
                dry_run=ctx.dry_run,
            )
        except Exception as exc:
            logger.error("backup_failed", extra={"error": _describe(exc), "bucket": bucket})
            return JobResult.failed({"error": _describe(exc), "bucket": bucket})
    for failure in counters["failures"]:
        logger.error("backup_failed", extra={"error": failure, "bucket": bucket})
    if counters["failures"]:
        return JobResult.failed(counters)
    logger.info("backup_shipped", extra={part: counters[part] for part in ("db", "raw", "text")})
    return JobResult.ok(counters)


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--database",
        default=DEFAULT_DATABASE,
        help=f"the database to dump, by name or DSN (default {DEFAULT_DATABASE})",
    )


def main(argv: list[str] | None = None) -> int:
    """Timer entrypoint. Exit 0 only when the dump and every raw file are in the bucket
    and the text store's part went as far as its time allowed."""
    return run_job(
        JOB_SLUG,
        _handler,
        argv=argv,
        description="Nightly backup of the database and the raw and text stores to GCS (#434)",
        prog="python -m usa_wa_api.backup.run",
        extra_args=_add_args,
        needs_db=False,
        dry_run_help="Dump and verify the database and hash the stores, but upload nothing.",
    )


if __name__ == "__main__":
    raise SystemExit(main())
