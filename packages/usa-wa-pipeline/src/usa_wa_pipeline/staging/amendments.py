"""Amendment staging row-builders (#719): raw wires → natural-key rows.

Two builders, one per staging model: ``AmendmentService.GetAmendments(year)`` rows
(``stg_wsl_amendments``, keyed ``(year, name, floor_number, ordinal)``, D1) and the
``LegislativeDocumentService`` amendment list (``stg_wsl_amendment_documents``, keyed
``(biennium, name)``), whose ``Type`` is the chamber a committee amendment's wire lacks (E1).

The year and biennium a wire answers for come from its resource id. No upstream string is
parsed: ``Name``, ``FloorAction`` and the document ``Description`` are carried as served, only
trimmed (2013's ``5805 AMS .... S2028.1 `` is the one padded amendment name, and its document's
name is not).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from typing import Any

from clearinghouse_core.rawstore import RawStore
from clearinghouse_domain_legislative.terms import biennium_for_date
from usa_wa_adapter_legislature import parsing
from usa_wa_adapter_legislature.resources import (
    AMENDMENT_DOCUMENTS_RESOURCE_PREFIX,
    AMENDMENTS_RESOURCE_PREFIX,
    parse_amendment_documents_resource_id,
    parse_amendments_resource_id,
)
from usa_wa_common.legislative_calendar import SITE_TZ
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA, latest_wires, provenance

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


def _trim(value: Any) -> str | None:
    """A padded WSL code as its text; blank is null."""
    return (str(value).strip() or None) if value is not None else None


def _moment(value: datetime | date | None) -> datetime | None:
    """A wire timestamp as a naive UTC instant, or ``None`` for WSL's ``0001-01-01`` null.

    WSL serves no offset, and its clock is the Legislature's: the times of day it carries
    (2007-2015) peak at 10:00-21:00, the Pacific floor's hours (#719 CR 1). So the value is
    read as Pacific wall-clock and converted, DST included; a date-only value is midnight
    Pacific. Naive, as every staged TIMESTAMP is UTC by convention."""
    if value is None or value.year == 1:
        return None
    if not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day)
    return value.replace(tzinfo=SITE_TZ).astimezone(UTC).replace(tzinfo=None)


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
    moment = _moment(row.get("FloorActionDate"))
    return (
        moment is None,
        moment or datetime.min,
        _trim(row.get("FloorAction")) or "",
        _content(row),
    )


def _numbered(rows: list[dict[str, Any]]) -> Iterator[tuple[int, dict[str, Any]]]:
    groups: dict[tuple[Any, Any], list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault((_trim(row.get("Name")), row.get("FloorNumber")), []).append(row)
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
    is null; a time is WSL's Pacific wall-clock, staged as UTC (:func:`_moment`).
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
                    "name": _trim(row.get("Name")),
                    "floor_number": row.get("FloorNumber"),
                    "ordinal": ordinal,
                    "bill_id": row.get("BillId"),
                    "bill_number": row.get("BillNumber"),
                    "legislative_session": row.get("LegislativeSession"),
                    "amendment_type": _trim(row.get("Type")),
                    "agency": row.get("Agency"),
                    "sponsor_name": row.get("SponsorName"),
                    "description": row.get("Description"),
                    "drafter": row.get("Drafter"),
                    "floor_action": _trim(row.get("FloorAction")),
                    "floor_action_date": _moment(row.get("FloorActionDate")),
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
        _moment(row.get("HtmLastModifiedDate")) or datetime.min,
        _moment(row.get("PdfLastModifiedDate")) or datetime.min,
        _content(row),
    )


def amendment_document_rows(
    store: RawStore, *, parse: Parser = parsing.parse_amendment_documents
) -> list[dict[str, Any]]:
    """``amendment-documents:<biennium>`` wires → one row per ``(biennium, name)``.

    The biennium is the request's. ``chamber`` is the document's ``Type``, trimmed (E1). The
    audit saw one document per name; should a name repeat, the newest modified copy stages
    and ``copies`` counts them."""
    rows = []
    for resource_id, body in latest_wires(store, AMENDMENT_DOCUMENTS_RESOURCE_PREFIX):
        biennium = parse_amendment_documents_resource_id(resource_id)
        by_name: dict[Any, list[dict[str, Any]]] = {}
        for row in parse(body):
            by_name.setdefault(_trim(row.get("Name")), []).append(row)
        for name, copies in by_name.items():
            row = max(copies, key=_recency)
            rows.append(
                {
                    "biennium": biennium,
                    "name": name,
                    "chamber": _trim(row.get("Type")),
                    "bill_id": row.get("BillId"),
                    "document_class": row.get("Class"),
                    "short_friendly_name": row.get("ShortFriendlyName"),
                    "long_friendly_name": row.get("LongFriendlyName"),
                    "description": row.get("Description"),
                    "htm_url": row.get("HtmUrl"),
                    "htm_create_date": _moment(row.get("HtmCreateDate")),
                    "htm_last_modified_date": _moment(row.get("HtmLastModifiedDate")),
                    "pdf_url": row.get("PdfUrl"),
                    "pdf_create_date": _moment(row.get("PdfCreateDate")),
                    "pdf_last_modified_date": _moment(row.get("PdfLastModifiedDate")),
                    "copies": len(copies),
                    **provenance(store, resource_id),
                }
            )
    rows.sort(key=lambda r: (r["biennium"], r["name"] or ""))
    return rows
