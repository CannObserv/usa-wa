"""Amendment staging row-builders (#719): raw wires → natural-key rows.

One builder per staging model: ``AmendmentService.GetAmendments(year)`` rows
(``stg_wsl_amendments``, keyed ``(year, name, floor_number, ordinal)``, D1) and the
``LegislativeDocumentService`` amendment list (``stg_wsl_amendment_documents``, keyed
``(biennium, name)``), whose ``Type`` is the chamber a committee amendment's wire lacks (E1).
The same service's bill list (``stg_wsl_bill_documents``, #748) has the same shape.

The year and biennium a wire answers for come from its resource id. No upstream string is
parsed: ``Name``, ``FloorAction`` and the document ``Description`` are carried as served, only
trimmed (2013's ``5805 AMS .... S2028.1 `` is the one padded amendment name, and its document's
name is not).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date, datetime
from typing import Any

from clearinghouse_core.rawstore import RawStore
from clearinghouse_domain_legislative.terms import biennium_for_date
from usa_wa_adapter_legislature import parsing
from usa_wa_adapter_legislature.resources import (
    AMENDMENT_DOCUMENTS_RESOURCE_PREFIX,
    AMENDMENTS_RESOURCE_PREFIX,
    BILL_DOCUMENTS_RESOURCE_PREFIX,
    parse_amendment_documents_resource_id,
    parse_amendments_resource_id,
    parse_bill_documents_resource_id,
)
from usa_wa_pipeline.staging.common import (
    PROVENANCE_SCHEMA,
    latest_wires,
    pacific_moment,
    provenance,
    trimmed,
)

Parser = Callable[[bytes], list[dict[str, Any]]]

AMENDMENT_SCHEMA = {
    "year": "BIGINT",
    "biennium": "VARCHAR",
    "name": "VARCHAR",
    "floor_number": "BIGINT",
    "ordinal": "BIGINT",
    "bill_id": "VARCHAR",
    "bill_number": "BIGINT",
    "legislative_session": "VARCHAR",
    "amendment_type": "VARCHAR",
    "agency": "VARCHAR",
    "sponsor_name": "VARCHAR",
    "description": "VARCHAR",
    "drafter": "VARCHAR",
    "floor_action": "VARCHAR",
    "floor_action_date": "TIMESTAMP",
    "document_exists": "BOOLEAN",
    "htm_url": "VARCHAR",
    "pdf_url": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
AMENDMENT_DOCUMENT_SCHEMA = {
    "biennium": "VARCHAR",
    "name": "VARCHAR",
    "chamber": "VARCHAR",
    "bill_id": "VARCHAR",
    "document_class": "VARCHAR",
    "short_friendly_name": "VARCHAR",
    "long_friendly_name": "VARCHAR",
    "description": "VARCHAR",
    "htm_url": "VARCHAR",
    "htm_create_date": "TIMESTAMP",
    "htm_last_modified_date": "TIMESTAMP",
    "pdf_url": "VARCHAR",
    "pdf_create_date": "TIMESTAMP",
    "pdf_last_modified_date": "TIMESTAMP",
    "copies": "BIGINT",
    **PROVENANCE_SCHEMA,
}
#: The ``Bills`` list (#748): the same row, its ``Type`` no chamber (``Session Laws``).
BILL_DOCUMENT_SCHEMA = {
    ("document_type" if column == "chamber" else column): type_
    for column, type_ in AMENDMENT_DOCUMENT_SCHEMA.items()
}


def _content(row: dict[str, Any]) -> tuple[str, ...]:
    """A row's whole content as comparable text: the last tie-break, so an order never
    depends on the wire's."""
    return tuple(f"{key}={row[key]!r}" for key in sorted(row))


def _distinct(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The wire's rows with exact duplicates collapsed (13 in the archive, Q2)."""
    seen: dict[tuple[str, ...], dict[str, Any]] = {}
    for row in rows:
        seen.setdefault(_content(row), row)
    return list(seen.values())


def _order(row: dict[str, Any]) -> tuple[bool, datetime, str, tuple[str, ...]]:
    """D1's ordinal order within ``(year, name, floor_number)``: the action date, nulls last,
    then the trimmed action, then the content."""
    moment = pacific_moment(row.get("FloorActionDate"))
    return (
        moment is None,
        moment or datetime.min,
        trimmed(row.get("FloorAction")) or "",
        _content(row),
    )


def _numbered(rows: list[dict[str, Any]]) -> Iterator[tuple[int, dict[str, Any]]]:
    groups: dict[tuple[Any, Any], list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault((trimmed(row.get("Name")), row.get("FloorNumber")), []).append(row)
    for group in groups.values():
        yield from enumerate(sorted(group, key=_order), start=1)


def amendment_rows(
    store: RawStore, *, parse: Parser = parsing.parse_amendments
) -> list[dict[str, Any]]:
    """``amendments:<year>`` wires → one row per distinct wire row, keyed ``(year, name,
    floor_number, ordinal)`` (D1).

    ``ordinal`` numbers the rows sharing ``(name, floor_number)`` (the 42 conference pairs) by
    :func:`_order`, never by wire order (the wire sorts by ``FloorNumber`` and the pairs tie
    at 0). ``name``, ``floor_action`` and ``amendment_type`` are trimmed; WSL's ``0001-01-01``
    is null; a time is WSL's Pacific wall-clock, staged as UTC (:func:`pacific_moment`).
    An empty year stages nothing."""
    rows = []
    for resource_id, body in latest_wires(store, AMENDMENTS_RESOURCE_PREFIX):
        year = parse_amendments_resource_id(resource_id)
        biennium = biennium_for_date(date(year, 1, 1))
        for ordinal, row in _numbered(_distinct(parse(body))):
            rows.append(
                {
                    "year": year,
                    "biennium": biennium,
                    "name": trimmed(row.get("Name")),
                    "floor_number": row.get("FloorNumber"),
                    "ordinal": ordinal,
                    "bill_id": row.get("BillId"),
                    "bill_number": row.get("BillNumber"),
                    "legislative_session": row.get("LegislativeSession"),
                    "amendment_type": trimmed(row.get("Type")),
                    "agency": row.get("Agency"),
                    "sponsor_name": row.get("SponsorName"),
                    "description": row.get("Description"),
                    "drafter": row.get("Drafter"),
                    "floor_action": trimmed(row.get("FloorAction")),
                    "floor_action_date": pacific_moment(row.get("FloorActionDate")),
                    "document_exists": row.get("DocumentExists"),
                    "htm_url": row.get("HtmUrl"),
                    "pdf_url": row.get("PdfUrl"),
                    **provenance(store, resource_id),
                }
            )
    rows.sort(key=lambda r: (r["year"], r["name"] or "", r["floor_number"] or 0, r["ordinal"]))
    return rows


def _recency(row: dict[str, Any]) -> tuple[datetime, datetime, tuple[str, ...]]:
    return (
        pacific_moment(row.get("HtmLastModifiedDate")) or datetime.min,
        pacific_moment(row.get("PdfLastModifiedDate")) or datetime.min,
        _content(row),
    )


def _document_rows(
    store: RawStore,
    prefix: str,
    biennium_of: Callable[[str], str],
    parse: Parser,
    type_column: str,
) -> list[dict[str, Any]]:
    """One row per ``(biennium, name)`` of a ``GetAllDocumentsByClass`` list, WSL's ``Type``
    under ``type_column``. The biennium is the request's. The audit saw one document per name;
    should a name repeat, the newest modified copy stages and ``copies`` counts them."""
    rows = []
    for resource_id, body in latest_wires(store, prefix):
        biennium = biennium_of(resource_id)
        by_name: dict[Any, list[dict[str, Any]]] = {}
        for row in parse(body):
            by_name.setdefault(trimmed(row.get("Name")), []).append(row)
        for name, copies in by_name.items():
            row = max(copies, key=_recency)
            rows.append(
                {
                    "biennium": biennium,
                    "name": name,
                    type_column: trimmed(row.get("Type")),
                    "bill_id": row.get("BillId"),
                    "document_class": row.get("Class"),
                    "short_friendly_name": row.get("ShortFriendlyName"),
                    "long_friendly_name": row.get("LongFriendlyName"),
                    "description": row.get("Description"),
                    "htm_url": row.get("HtmUrl"),
                    "htm_create_date": pacific_moment(row.get("HtmCreateDate")),
                    "htm_last_modified_date": pacific_moment(row.get("HtmLastModifiedDate")),
                    "pdf_url": row.get("PdfUrl"),
                    "pdf_create_date": pacific_moment(row.get("PdfCreateDate")),
                    "pdf_last_modified_date": pacific_moment(row.get("PdfLastModifiedDate")),
                    "copies": len(copies),
                    **provenance(store, resource_id),
                }
            )
    rows.sort(key=lambda r: (r["biennium"], r["name"] or ""))
    return rows


def amendment_document_rows(
    store: RawStore, *, parse: Parser = parsing.parse_amendment_documents
) -> list[dict[str, Any]]:
    """``amendment-documents:<biennium>`` wires → one row per ``(biennium, name)``;
    ``chamber`` is the document's ``Type``, trimmed (E1)."""
    return _document_rows(
        store,
        AMENDMENT_DOCUMENTS_RESOURCE_PREFIX,
        parse_amendment_documents_resource_id,
        parse,
        "chamber",
    )


def bill_document_rows(
    store: RawStore, *, parse: Parser = parsing.parse_bill_documents
) -> list[dict[str, Any]]:
    """``bill-documents:<biennium>`` wires (#748) → one row per ``(biennium, name)``."""
    return _document_rows(
        store,
        BILL_DOCUMENTS_RESOURCE_PREFIX,
        parse_bill_documents_resource_id,
        parse,
        "document_type",
    )
