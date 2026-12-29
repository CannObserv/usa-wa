"""The conformed document versions (#748, spec § The dataset): ``legislative_document_versions``.
Published, one file per biennium.

``stg_bill_text_versions`` ⨝ WSL's two document lists ⨝ ``bill_versions``: one row per
document per unbroken run of identical bytes, keyed ``(biennium, document_class,
document_name, captured_at)``. The key is structural: no registry kind.

- **Only confirmed bytes.** A version whose address wouldn't resolve is left out and counted.
- **Four columns describe the document, not the version** (``document_type``,
  ``document_kind``, ``bill_id``, ``bill_key``): they follow WSL's newest list. A document that
  has left the list keeps its rows, and what the store last recorded of it: "we hold this text"
  stays true, so here absence upstream is no retraction.
- **``bill_key`` is a link, not an identity:** an original bill and its engrossed text can carry
  one ``BillId``. Null when no bill version answers to it (WSL's few unlisted resolutions).
- **A class WSL has never listed is left out and counted.** It names no list to cite, and must
  not fail a build every other dataset waits on; staging warns.
- **A row cites its list,** as every conformed row cites a raw resource (#313); the text store
  itself is named by ``raw_uri``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.resources import (
    amendment_documents_resource_id,
    bill_documents_resource_id,
)
from usa_wa_pipeline.staging.bill_text import VERSION_SCHEMA

CLASS_BILLS = "Bills"
CLASS_AMENDMENTS = "Amendments"
#: WSL's ``Class`` → the raw resource holding a biennium's list.
LISTS = {
    CLASS_BILLS: bill_documents_resource_id,
    CLASS_AMENDMENTS: amendment_documents_resource_id,
}
#: The same vocabulary as the published ``enum`` (#748): a new class is a contract change.
DOCUMENT_CLASSES: tuple[str, ...] = tuple(LISTS)

#: The staged columns, less the store's run, ``bill_key`` beside the id it resolves.
DOCUMENT_VERSION_SCHEMA = {
    name: type_
    for column, staged in VERSION_SCHEMA.items()
    if column != "run_id"
    for name, type_ in (
        [(column, staged), ("bill_key", "VARCHAR")] if column == "bill_id" else [(column, staged)]
    )
}

#: ``(biennium, class, name)`` → the list's ``(type, kind, bill id)``.
Listed = dict[tuple[str, str, str | None], tuple[str | None, str | None, str | None]]


def _index(
    bill_documents: Iterable[dict[str, Any]], amendment_documents: Iterable[dict[str, Any]]
) -> Listed:
    lists = (
        (CLASS_BILLS, "document_type", bill_documents),
        (CLASS_AMENDMENTS, "chamber", amendment_documents),
    )
    return {
        (row["biennium"], document_class, row["name"]): (
            row[type_column],
            row["short_friendly_name"],
            row["bill_id"],
        )
        for document_class, type_column, rows in lists
        for row in rows
    }


def document_version_rows(
    versions: list[dict[str, Any]],
    *,
    bill_documents: list[dict[str, Any]],
    amendment_documents: list[dict[str, Any]],
    bill_versions: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], Counter]:
    """Staged versions → published rows, in staged (key) order, and what was counted."""
    counters: Counter = Counter(
        published=0, unconfirmed=0, unlisted=0, bill_unmatched=0, unknown_class=0
    )
    listed = _index(bill_documents, amendment_documents)
    bills = {(b["biennium"], b["bill_id"]): b["bill_key"] for b in bill_versions}
    rows = []
    for version in versions:
        if version["raw_uri"] is None:
            counters["unconfirmed"] += 1
            continue
        biennium, document_class = version["biennium"], version["document_class"]
        if document_class not in LISTS:
            counters["unknown_class"] += 1
            continue
        named = listed.get((biennium, document_class, version["document_name"]))
        if named is None:
            counters["unlisted"] += 1
            named = (version["document_type"], version["document_kind"], version["bill_id"])
        document_type, document_kind, bill_id = named
        bill_key = bills.get((biennium, bill_id))
        if bill_id is not None and bill_key is None:
            counters["bill_unmatched"] += 1
        row = {
            **version,
            "document_type": document_type,
            "document_kind": document_kind,
            "bill_id": bill_id,
            "bill_key": bill_key,
            "source": WSL_SOURCE_SLUG,
            "resource_id": LISTS[document_class](biennium),
        }
        rows.append({column: row[column] for column in DOCUMENT_VERSION_SCHEMA})
        counters["published"] += 1
    return rows, counters
