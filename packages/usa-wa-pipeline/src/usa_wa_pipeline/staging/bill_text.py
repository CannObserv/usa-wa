"""Preserved-text staging (#748): the text store's run manifests → versions of a document.

``stg_bill_text_versions``, keyed ``(biennium, document_class, document_name, captured_at)``:
one row per **unbroken run of identical bytes** (owner's D5), so a file that changes and
changes back is three versions. Every version held is staged. ``raw_uri`` is null until the
bucket is confirmed to hold its bytes, and the conformed tier publishes only the rest.

- **The manifests are the record.** Each entry kept the document's whole row from WSL's list,
  because a document can leave the list, and nothing here opens a stored file.
- **As of capture:** the URLs and the dates, from the entry that first fetched the version.
- **As of the document's newest entry, a 304 or a 404 included:** its type, kind and bill, which
  WSL updates and which describe the document rather than a version.
- **``superseded_at`` counts every version held,** confirmed or not: what was replaced was
  replaced, and a date once published doesn't move when the newer bytes reach the bucket.

**A history with a run missing is not rebuilt.** Without the run that held a newer version, the
older one would read as the newest again. So when a manifest is damaged, or one the receipt
confirms is gone from this host, the versions last built stand until it is repaired. A damaged
manifest never fails the build, which would hold back every other dataset. The nightly's
``text_receipt`` step names the run and reports the night.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import duckdb

from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawStore
from clearinghouse_core.receipt import StoreReceipt
from usa_wa_adapter_legislature.bill_text.plan import LAST_MODIFIED_KEY, LISTED_DOCUMENT_KEY
from usa_wa_adapter_legislature.bill_text.resources import file_url, parse_text_id
from usa_wa_pipeline.staging.common import (
    PROVENANCE_SCHEMA,
    pacific_moment,
    provenance,
    trimmed,
)

logger = get_logger(__name__)

VERSION_SCHEMA = {
    "biennium": "VARCHAR",
    "document_class": "VARCHAR",
    "document_name": "VARCHAR",
    "captured_at": "TIMESTAMP",
    "superseded_at": "TIMESTAMP",
    "document_type": "VARCHAR",
    "document_kind": "VARCHAR",
    "bill_id": "VARCHAR",
    "raw_sha256": "VARCHAR",
    "raw_uri": "VARCHAR",
    "raw_bytes": "BIGINT",
    "htm_url": "VARCHAR",
    "pdf_url": "VARCHAR",
    "document_created_at": "TIMESTAMP",
    "listed_modified_at": "TIMESTAMP",
    "served_modified_at": "TIMESTAMP",
    **PROVENANCE_SCHEMA,
}


Row = dict[str, Any]


@dataclass(slots=True)
class _Entry:
    """What one manifest entry says, read once."""

    resource_id: str
    at: datetime
    #: The document as WSL's list then described it: type, kind and bill.
    described: Row
    #: The bytes a 200 brought, and what the entry says as of that capture.
    sha256: str | None
    capture: Row


@dataclass(slots=True)
class _Document:
    """One document's captures, and how its newest entry describes it."""

    captures: list[_Entry] = field(default_factory=list)
    newest: _Entry | None = None


@dataclass(slots=True)
class _History:
    """The store as its manifests tell it."""

    documents: dict[str, _Document] = field(default_factory=dict)
    #: The hashes the receipt confirms in the bucket.
    confirmed: set[str] = field(default_factory=set)
    #: Runs that should be here and can't be read.
    unread: list[str] = field(default_factory=list)


def _utc(stamp: str) -> datetime:
    """A manifest's ISO time as a naive UTC instant, the staged form."""
    return datetime.fromisoformat(stamp).astimezone(UTC).replace(tzinfo=None)


def _served(header: str | None) -> datetime | None:
    """An HTTP date as a naive UTC instant; ``None`` for one that is absent or unreadable."""
    try:
        at = parsedate_to_datetime(header) if header else None
    except ValueError:
        return None
    return at.astimezone(UTC).replace(tzinfo=None) if at and at.tzinfo else None


def _listed_moment(value: str | None) -> datetime | None:
    return pacific_moment(datetime.fromisoformat(value)) if value else None


def _pdf_url(listed: str | None) -> str | None:
    """The PDF's URL in the form the HTM's was asked for (https, encoded: WSL prints names
    raw, a ``#`` included); as listed when it isn't on the file server."""
    try:
        return file_url(listed) if listed else None
    except ValueError:
        return listed


def _entry(entry: Mapping[str, Any]) -> _Entry:
    listed = entry[LISTED_DOCUMENT_KEY]
    parse_text_id(entry["resource_id"])
    captured = entry["status"] == "ok"
    return _Entry(
        resource_id=entry["resource_id"],
        at=_utc(entry["fetched_at"]),
        described={
            "document_type": trimmed(listed["Type"]),
            "document_kind": listed["ShortFriendlyName"],
            "bill_id": listed["BillId"],
        },
        sha256=entry["sha256"] if captured else None,
        capture={
            "raw_bytes": entry["bytes"],
            "htm_url": entry["url"],
            "pdf_url": _pdf_url(listed["PdfUrl"]),
            "document_created_at": _listed_moment(listed["HtmCreateDate"]),
            "listed_modified_at": _listed_moment(listed["HtmLastModifiedDate"]),
            "served_modified_at": _served(entry.get(LAST_MODIFIED_KEY)),
        }
        if captured
        else {},
    )


def _entries(store: RawStore, path: Path) -> list[_Entry] | None:
    """A manifest's entries, or ``None`` for one that is damaged in any way: a run is read
    whole or not at all."""
    try:
        return [_entry(entry) for entry in store.read_manifest(path)["entries"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.error(
            "bill_text_manifest_unreadable",
            extra={"path": str(path), "error": f"{type(exc).__name__}: {exc}"},
        )
        return None


def _read(store: RawStore, receipt: StoreReceipt | None) -> _History:
    """Every run's entries. A hash is confirmed by any run the receipt names, unless it is
    listed there as missing: the address names the bytes, not the run that sent them."""
    history = _History()
    runs = receipt.runs.get(store.source, {}) if receipt else {}
    here = set()
    for path in store.manifest_paths():
        run_id = path.stem
        here.add(run_id)
        entries = _entries(store, path)
        if entries is None:
            history.unread.append(run_id)
            continue
        for entry in entries:
            document = history.documents.setdefault(entry.resource_id, _Document())
            if document.newest is None or entry.at >= document.newest.at:
                document.newest = entry
            if entry.sha256 is not None:
                document.captures.append(entry)
                if run_id in runs:
                    history.confirmed.add(entry.sha256)
    history.confirmed.difference_update(*runs.values())
    history.unread = sorted({*history.unread, *(runs.keys() - here)})
    return history


def _versions(document: _Document) -> list[_Entry]:
    """The first capture of each unbroken run of identical bytes, oldest first."""
    versions: list[_Entry] = []
    for capture in sorted(document.captures, key=lambda c: c.at):
        if not versions or versions[-1].sha256 != capture.sha256:
            versions.append(capture)
    return versions


def _raw_uri(store: RawStore, receipt: StoreReceipt, sha256: str) -> str:
    """Where the backup puts an object (``usa_wa_api.backup.raw_mirror``, its text layout)."""
    return f"gs://{receipt.bucket}/text/{store.source}/objects/{sha256[:2]}/{sha256}"


def unread_runs(store: RawStore, receipt: StoreReceipt | None) -> list[str]:
    """The runs missing from the history: damaged here, or confirmed in the bucket and gone."""
    return _read(store, receipt).unread


def last_built(session: duckdb.DuckDBPyConnection, relation: str) -> list[Row]:
    """The rows ``relation`` holds from the build before; none if it isn't there, or has
    another shape."""
    try:
        table = session.sql(f"select * from {relation}")  # noqa: S608
    except duckdb.CatalogException:
        return []
    if table.columns != list(VERSION_SCHEMA):
        return []
    return [dict(zip(table.columns, row, strict=True)) for row in table.fetchall()]


def version_rows(
    store: RawStore,
    receipt: StoreReceipt | None,
    *,
    last_good: Callable[[], list[Row]] = list,
) -> list[Row]:
    """Every version of every document held, by document, oldest first.

    ``last_good`` gives the rows built before: they stand in for a history with a run missing.
    With none built before, what can be read is staged."""
    history = _read(store, receipt)
    if history.unread:
        kept = last_good()
        logger.error(
            "bill_text_history_incomplete",
            extra={"unread_runs": history.unread, "rows_kept": len(kept)},
        )
        if kept:
            return kept
    rows = []
    for resource_id, document in history.documents.items():
        biennium, document_class, name = parse_text_id(resource_id)
        versions = _versions(document)
        for place, version in enumerate(versions, start=1):
            confirmed = receipt is not None and version.sha256 in history.confirmed
            row = {
                "biennium": biennium,
                "document_class": document_class,
                "document_name": name,
                "captured_at": version.at,
                "superseded_at": versions[place].at if place < len(versions) else None,
                **document.newest.described,
                "raw_sha256": version.sha256,
                "raw_uri": _raw_uri(store, receipt, version.sha256) if confirmed else None,
                **version.capture,
                **provenance(store, resource_id),
            }
            rows.append({column: row[column] for column in VERSION_SCHEMA})
    rows.sort(
        key=lambda r: (r["biennium"], r["document_class"], r["document_name"], r["captured_at"])
    )
    return rows
