"""Import a source audit's oversize research recordings into the raw store (#728).

    python -m clearinghouse_core.research_import --source SLUG --issue N
        --oversize docs/research/cassettes/N/OVERSIZE.tsv --cassettes DIR [--root PATH]
        [--dry-run]

A source audit records every request it makes (vcrpy, #643). A recording over the 256 K
cassette ceiling is not committed: ``OVERSIZE.tsv`` keeps its name, URL, status, byte count,
SHA-256 and fetch time. This reads each row's cassette off disk (``<cassettes>/<name>.yaml``),
checks the body against the row, and writes every body to the raw store in one run, through
:func:`~clearinghouse_core.rawstore.ingest_recordings`, which keeps the recording's own URL and
fetch time. The bytes are then backed up with the rest of the store (#434), and a harvest can
adopt one under its own resource id at no cost.

**It never makes a request.** It reads YAML and writes files: no HTTP client is imported here,
and a test refuses every socket path while it runs. Every row is checked before the first byte
is written, so a refusal (a non-200, a byte count or digest that disagrees, a missing cassette)
leaves the store as it was. A re-run skips what is already imported. ``--dry-run`` checks
everything and writes nothing. No database: the run manifest is the record.
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import yaml

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import (
    RawStore,
    Recording,
    get_raw_root,
    ingest_recordings,
    research_resource_id,
)

logger = get_logger(__name__)

JOB_SLUG = "research-import"

#: The columns every ``OVERSIZE.tsv`` carries (#643). A ``resource_id`` column, when
#: present (#728), must name the id the import computes.
OVERSIZE_FIELDS = ("name", "url", "status", "bytes", "sha256", "fetched_utc")

#: The only recorded status the import takes: a harvest stores no body for any other.
_OK_STATUS = 200


@dataclass(frozen=True)
class RecordedResponse:
    """The response half of a one-interaction vcrpy cassette."""

    body: bytes
    status: int
    content_type: str | None
    #: The request URI the recorder saw, checked against the row's ``url`` (CR 1).
    request_uri: str


def read_recorded_response(path: Path) -> RecordedResponse:
    """Read the one response a research cassette holds.

    vcrpy writes a body it can decode as a YAML ``str`` and anything else as ``bytes``
    (``!!binary``); the wire is the str's UTF-8 encoding, which is what the recorder decoded
    (``decode_compressed_response=True``) and what a harvest archives.
    """
    # The C SafeLoader where libyaml is built (a 1.5 MB body parses in a fraction of the pure
    # Python time), else the pure SafeLoader: a safe loader either way, which S506 cannot see.
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    document = yaml.load(path.read_text(encoding="utf-8"), Loader=loader)  # noqa: S506
    try:
        interactions = document["interactions"]
        if len(interactions) != 1:
            raise ValueError(
                f"{path.name}: holds {len(interactions)} interactions, not one interaction"
            )
        request, response = interactions[0]["request"], interactions[0]["response"]
        raw = response["body"]["string"]
        status = int(response["status"]["code"])
        request_uri = request["uri"]
        headers = response.get("headers") or {}
    except (KeyError, TypeError, IndexError) as exc:
        # CR 2: a refusal that names the file, not a traceback that names a key.
        raise ValueError(f"{path.name}: not a vcrpy cassette ({exc!r})") from exc
    body = raw if isinstance(raw, bytes) else (raw or "").encode("utf-8")
    content_type = next(
        (v[0] for k, v in headers.items() if k.lower() == "content-type" and v),
        None,
    )
    return RecordedResponse(body, status, content_type, request_uri)


def _parse_utc(value: str) -> datetime:
    """``YYYY-MM-DDTHH:MM:SS[.ffffff]Z``, the form an audit's ledger writes."""
    stamp = value.strip()
    if not stamp.endswith("Z"):
        raise ValueError(f"fetched_utc {value!r} is not a UTC ``Z`` timestamp")
    fmt = "%Y-%m-%dT%H:%M:%S.%fZ" if "." in stamp else "%Y-%m-%dT%H:%M:%SZ"
    return datetime.strptime(stamp, fmt).replace(tzinfo=UTC)


def _recording(issue: int, row: dict[str, str], cassettes: Path) -> Recording:
    """One ``OVERSIZE.tsv`` row and its cassette, checked against each other."""
    name = row.get("name") or ""
    missing = [f for f in OVERSIZE_FIELDS if not row.get(f)]
    if missing:
        # CR 2: a short row (DictReader fills absent cells with None) is refused by name.
        raise ValueError(f"{name or row}: OVERSIZE.tsv row has no {missing}")
    resource_id = research_resource_id(issue, name)
    stated = (row.get("resource_id") or "").strip()
    if stated and stated != resource_id:
        raise ValueError(f"{name}: OVERSIZE.tsv resource_id {stated!r}, not {resource_id!r}")
    if int(row["status"]) != _OK_STATUS:
        raise ValueError(f"{name}: OVERSIZE.tsv status {row['status']}, not {_OK_STATUS}")
    path = cassettes / f"{name}.yaml"
    if not path.is_file():
        raise ValueError(f"{name}: no recording at {path}")
    response = read_recorded_response(path)
    if response.status != _OK_STATUS:
        raise ValueError(f"{name}: the recording's status is {response.status}")
    if row["url"].split("#", 1)[0] != response.request_uri:
        # CR 1: the row's url becomes the manifest's provenance; a fragment may name the SOAP
        # operation, but the address must be the one the recording asked.
        raise ValueError(f"{name}: url {row['url']!r} is not the recorded {response.request_uri!r}")
    if len(response.body) != int(row["bytes"]):
        raise ValueError(f"{name}: {len(response.body)} bytes recorded, {row['bytes']} listed")
    return Recording(
        resource_id=resource_id,
        body=response.body,
        url=row["url"],
        fetched_at=_parse_utc(row["fetched_utc"]),
        content_type=response.content_type,
        expected_sha256=row["sha256"],
    )


def plan_import(issue: int, oversize: Path, cassettes: Path) -> list[Recording]:
    """Every ``OVERSIZE.tsv`` row as a :class:`Recording`; ``ValueError`` on the first refusal.

    The digest itself is checked by :func:`ingest_recordings`, before anything is written.
    """
    with oversize.open(newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))
    return [_recording(issue, row, cassettes) for row in rows]


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")
    parser.add_argument("--source", required=True, help="Source slug the audit studied.")
    parser.add_argument("--issue", required=True, type=int, help="The audit's issue number.")
    parser.add_argument("--oversize", required=True, type=Path, help="The audit's OVERSIZE.tsv.")
    parser.add_argument(
        "--cassettes", required=True, type=Path, help="Directory holding <name>.yaml recordings."
    )


async def _import_job(ctx: JobContext) -> JobResult:
    """Harness handler: plan, verify, then write (unless ``--dry-run``)."""
    args = ctx.args
    root = Path(args.root) if args.root else get_raw_root()
    store = RawStore(root, args.source)
    try:
        recordings = plan_import(args.issue, args.oversize, args.cassettes)
        result = ingest_recordings(store, recordings, dry_run=ctx.dry_run)
    except ValueError as exc:
        logger.error("research_import_refused", extra={"issue": args.issue, "error": str(exc)})
        return JobResult.failed({"refused": str(exc)}, exit_code=1)
    counters = {
        "recordings": len(recordings),
        "imported": len(result.imported),
        "already": len(result.already),
        "bytes": result.bytes,
    }
    logger.info("research_import_done", extra={"issue": args.issue, **counters})
    return JobResult.ok(counters)


def main(argv: list[str] | None = None) -> int:
    """Import an audit's oversize recordings. Exit ``0`` landed (or already held) ·
    ``1`` refused, nothing written · ``2`` usage."""
    return run_job(
        JOB_SLUG,
        _import_job,
        argv=argv,
        prog="python -m clearinghouse_core.research_import",
        description="Import a source audit's oversize research recordings into the raw store.",
        extra_args=_add_args,
        needs_db=False,
        dry_run_help="check every recording against OVERSIZE.tsv and write nothing",
    )


if __name__ == "__main__":
    raise SystemExit(main())
