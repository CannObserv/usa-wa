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

**A run that can't be read keeps the versions it gave.** Without the run that brought a newer
version, the one before it would read as the newest again. So each row names its run
(``run_id``, not published), and a row last built from a run that is damaged now, or gone from
this host, joins the history as if the run were still there. A run that can be read is always
read, so nothing wrong is carried past its repair. A damaged manifest never fails the build,
which would hold back every other dataset; the nightly's ``text_receipt`` step names it.

**An address once given stands,** whatever run or receipt is lost, because nothing in the bucket
is deleted. Only a receipt that lists the object as missing takes it away.
"""

from __future__ import annotations

from collections.abc import Mapping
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
    "run_id": "VARCHAR",
    **PROVENANCE_SCHEMA,
}

Row = dict[str, Any]
#: ``(biennium, class, name)``, trimmed as every WSL code is staged.
Key = tuple[str, str, str]

#: What a row says of the document, and what it says as of the capture.
_DESCRIBED = ("document_type", "document_kind", "bill_id")
_CAPTURED = (
    "raw_bytes",
    "htm_url",
    "pdf_url",
    "document_created_at",
    "listed_modified_at",
    "served_modified_at",
)
#: Without these a row last built can't be placed in a history.
_PLACED = ("biennium", "document_class", "document_name", "captured_at", "raw_sha256", "run_id")


@dataclass(slots=True)
class _Entry:
    """What one manifest entry says, read once; or a row last built from one."""

    key: Key
    run_id: str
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

    documents: dict[Key, _Document] = field(default_factory=dict)
    #: The runs read whole.
    read: set[str] = field(default_factory=set)
    #: Runs that should be here and can't be read.
    unread: list[str] = field(default_factory=list)

    def add(self, entry: _Entry) -> None:
        document = self.documents.setdefault(entry.key, _Document())
        if document.newest is None or entry.at >= document.newest.at:
            document.newest = entry
        if entry.sha256 is not None:
            document.captures.append(entry)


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


def _entry(run_id: str, entry: Mapping[str, Any]) -> _Entry:
    listed = entry[LISTED_DOCUMENT_KEY]
    biennium, document_class, name = parse_text_id(entry["resource_id"])
    captured = entry["status"] == "ok"
    return _Entry(
        # A blank one stays as it is: null, it would fail the build.
        key=(biennium, trimmed(document_class) or document_class, trimmed(name) or name),
        run_id=run_id,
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
        return [_entry(path.stem, entry) for entry in store.read_manifest(path)["entries"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.error(
            "bill_text_manifest_unreadable",
            extra={"path": str(path), "error": f"{type(exc).__name__}: {exc}"},
        )
        return None


def _built_entry(row: Row) -> _Entry:
    """A row last built, as the capture it was built from."""
    return _Entry(
        key=(row["biennium"], row["document_class"], row["document_name"]),
        run_id=row["run_id"],
        resource_id=row["resource_id"],
        at=row["captured_at"],
        described={column: row[column] for column in _DESCRIBED},
        sha256=row["raw_sha256"],
        capture={column: row[column] for column in _CAPTURED},
    )


def _read(store: RawStore, receipt: StoreReceipt | None) -> _History:
    """Every run's entries, and the runs that should be here and can't be read."""
    history = _History()
    unread = set(receipt.runs.get(store.source, {})) if receipt else set()
    for path in store.manifest_paths():
        entries = _entries(store, path)
        if entries is None:
            unread.add(path.stem)
            continue
        history.read.add(path.stem)
        for entry in entries:
            history.add(entry)
    history.unread = sorted(unread - history.read)
    return history


def _addresses(
    store: RawStore, receipt: StoreReceipt | None, history: _History, built: list[Row]
) -> dict[str, str]:
    """Confirmed hash → its address in the bucket. A hash is confirmed by any run the receipt
    names: the address names the bytes, not the run that sent them. One given an address by the
    build before keeps it. The receipt takes one away only by listing it as missing."""
    addresses = {row["raw_sha256"]: row["raw_uri"] for row in built if row["raw_uri"]}
    if receipt is None:
        return addresses
    runs = receipt.runs.get(store.source, {})
    for document in history.documents.values():
        for capture in document.captures:
            if capture.run_id in runs:
                addresses[capture.sha256] = _raw_uri(store, receipt, capture.sha256)
    missing = set().union(*runs.values())
    return {sha: uri for sha, uri in addresses.items() if sha not in missing}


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
    """The rows ``relation`` holds from the build before, in today's columns: one it lacks is
    null. None if it isn't there, or its rows couldn't be placed in a history."""
    try:
        held = set(session.sql(f"select * from {relation} limit 0").columns)  # noqa: S608
    except duckdb.CatalogException:
        return []
    if not held.issuperset(_PLACED):
        return []
    columns = ", ".join(
        f"try_cast({column if column in held else 'null'} as {type_}) as {column}"
        for column, type_ in VERSION_SCHEMA.items()
    )
    rows = session.sql(f"select {columns} from {relation}").fetchall()  # noqa: S608
    return [dict(zip(VERSION_SCHEMA, row, strict=True)) for row in rows]


def version_rows(
    store: RawStore, receipt: StoreReceipt | None, *, built: list[Row] | None = None
) -> list[Row]:
    """Every version of every document held, by document, oldest first. ``built`` is the rows
    of the build before, for the runs that can't be read now and the addresses given."""
    built = built or []
    history = _read(store, receipt)
    carried = [row for row in built if row["run_id"] not in history.read]
    for row in carried:
        history.add(_built_entry(row))
    if history.unread or carried:
        # Nothing unread means a loss the operator knows of: the run was moved out.
        log = logger.error if history.unread else logger.warning
        log(
            "bill_text_history_incomplete",
            extra={
                "unread_runs": history.unread,
                "carried_runs": sorted({row["run_id"] for row in carried}),
                "versions_carried": len(carried),
            },
        )
    addresses = _addresses(store, receipt, history, built)
    rows = []
    for (biennium, document_class, name), document in history.documents.items():
        versions = _versions(document)
        for place, version in enumerate(versions, start=1):
            row = {
                "biennium": biennium,
                "document_class": document_class,
                "document_name": name,
                "captured_at": version.at,
                "superseded_at": versions[place].at if place < len(versions) else None,
                **document.newest.described,
                "raw_sha256": version.sha256,
                "raw_uri": addresses.get(version.sha256),
                **version.capture,
                "run_id": version.run_id,
                **provenance(store, version.resource_id),
            }
            rows.append({column: row[column] for column in VERSION_SCHEMA})
    rows.sort(
        key=lambda r: (r["biennium"], r["document_class"], r["document_name"], r["captured_at"])
    )
    return rows
