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

A manifest that doesn't parse costs its own rows and is logged. The harvest and the backup
each fail on one, so it is never quiet.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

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


@dataclass(slots=True)
class _Document:
    """One document's captures, and its row in the list its newest entry was asked from."""

    #: ``(fetched_at, sha256, what the entry says as of capture)``.
    captures: list[tuple[datetime, str, dict[str, Any]]] = field(default_factory=list)
    newest: datetime = datetime.min
    listed: Mapping[str, Any] = field(default_factory=dict)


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


def _as_of_capture(entry: Mapping[str, Any]) -> dict[str, Any]:
    listed = entry[LISTED_DOCUMENT_KEY]
    return {
        "raw_bytes": entry["bytes"],
        "htm_url": entry["url"],
        "pdf_url": _pdf_url(listed["PdfUrl"]),
        "document_created_at": _listed_moment(listed["HtmCreateDate"]),
        "listed_modified_at": _listed_moment(listed["HtmLastModifiedDate"]),
        "served_modified_at": _served(entry.get(LAST_MODIFIED_KEY)),
    }


def _manifests(store: RawStore) -> Iterator[dict[str, Any]]:
    for path in store.manifest_paths():
        try:
            yield store.read_manifest(path)
        except json.JSONDecodeError:
            logger.error("bill_text_manifest_unreadable", extra={"path": str(path)})


def _read(store: RawStore, receipt: StoreReceipt | None) -> tuple[dict[str, _Document], set[str]]:
    """Every document the manifests name, and the hashes the receipt confirms: those of each
    run it names, less any it lists as missing. The address names the bytes, so it doesn't
    matter which run sent them."""
    runs = receipt.runs.get(store.source, {}) if receipt else {}
    documents: dict[str, _Document] = {}
    confirmed: set[str] = set()
    for manifest in _manifests(store):
        in_bucket = manifest["run_id"] in runs
        for entry in manifest["entries"]:
            document = documents.setdefault(entry["resource_id"], _Document())
            at = _utc(entry["fetched_at"])
            if at >= document.newest:
                document.newest, document.listed = at, entry[LISTED_DOCUMENT_KEY]
            if entry["status"] == "ok":
                document.captures.append((at, entry["sha256"], _as_of_capture(entry)))
                if in_bucket:
                    confirmed.add(entry["sha256"])
    return documents, confirmed.difference(*runs.values())


def _versions(document: _Document) -> list[tuple[datetime, str, dict[str, Any]]]:
    """The first capture of each unbroken run of identical bytes, oldest first."""
    versions: list[tuple[datetime, str, dict[str, Any]]] = []
    for capture in sorted(document.captures, key=lambda c: c[0]):
        if not versions or versions[-1][1] != capture[1]:
            versions.append(capture)
    return versions


def _raw_uri(store: RawStore, receipt: StoreReceipt, sha256: str) -> str:
    """Where the backup puts an object (``usa_wa_api.backup.raw_mirror``, its text layout)."""
    return f"gs://{receipt.bucket}/text/{store.source}/objects/{sha256[:2]}/{sha256}"


def version_rows(store: RawStore, receipt: StoreReceipt | None) -> list[dict[str, Any]]:
    """Every version of every document held, by document, oldest first."""
    documents, confirmed = _read(store, receipt)
    rows = []
    for resource_id, document in documents.items():
        biennium, document_class, name = parse_text_id(resource_id)
        versions = _versions(document)
        ends = [at for at, _, _ in versions[1:]] + [None]
        for (captured_at, sha256, capture), superseded_at in zip(versions, ends, strict=False):
            row = {
                "biennium": biennium,
                "document_class": document_class,
                "document_name": name,
                "captured_at": captured_at,
                "superseded_at": superseded_at,
                "document_type": trimmed(document.listed["Type"]),
                "document_kind": document.listed["ShortFriendlyName"],
                "bill_id": document.listed["BillId"],
                "raw_sha256": sha256,
                "raw_uri": (
                    _raw_uri(store, receipt, sha256) if receipt and sha256 in confirmed else None
                ),
                **capture,
                **provenance(store, resource_id),
            }
            rows.append({column: row[column] for column in VERSION_SCHEMA})
    rows.sort(
        key=lambda r: (r["biennium"], r["document_class"], r["document_name"], r["captured_at"])
    )
    return rows
