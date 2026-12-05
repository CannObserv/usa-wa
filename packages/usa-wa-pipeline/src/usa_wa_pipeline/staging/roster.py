"""Roster-PDF staging rows (#306): the newest archived revision → member-year rows, and
its *Presidents of the Senate* table → officer rows (#479).

The roster is cumulative (1889→present), so staging parses only the newest
``legroster:<revision>`` wire by ``fetched_at`` — earlier revisions are strict
prefixes of it. The default parser runs the adapter's real extraction
(:mod:`usa_wa_adapter_legislature.roster_pdf`); tests inject a fake.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import asdict, replace
from typing import Any

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.roster_pdf.extraction import extract_pages
from usa_wa_adapter_legislature.roster_pdf.normalize import (
    PageWords,
    parse_district_pages_reporting,
)
from usa_wa_adapter_legislature.roster_pdf.officers import parse_president_pages
from usa_wa_adapter_legislature.roster_pdf.resources import ROSTER_RESOURCE_PREFIX
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA
from usa_wa_pipeline.staging.common import provenance as _provenance

ROSTER_SCHEMA = {
    "revision": "VARCHAR",
    "district": "BIGINT",
    "chamber": "VARCHAR",
    "year": "BIGINT",
    "order": "BIGINT",
    "name": "VARCHAR",
    "party_token": "VARCHAR",
    "annotation": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
ROSTER_COLUMNS = list(ROSTER_SCHEMA)

#: #479: one row per holder per session of the *Presidents of the Senate* table, as printed.
#: ``order`` is 1-based within the session (a successor printed under the first holder is 2);
#: ``title`` is what follows the name (``Lt. Governor``), null on a successor's row.
ROSTER_OFFICER_SCHEMA = {
    "revision": "VARCHAR",
    "year": "BIGINT",
    "order": "BIGINT",
    "name": "VARCHAR",
    "title": "VARCHAR",
    "residence": "VARCHAR",
    "annotation": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
ROSTER_OFFICER_COLUMNS = list(ROSTER_OFFICER_SCHEMA)


#: The last wire's word geometry, by its sha256 (CR 10): ``stg_roster_members`` and
#: ``stg_roster_officers`` read the same newest revision in one dbt process, and extracting
#: its 233 pages takes ~58 s. One entry, immutable, a pure function of the bytes.
_PAGES: tuple[str, tuple[PageWords, ...]] | None = None


def _pages(wire: bytes) -> tuple[PageWords, ...]:
    """The wire's pages, extracted once per distinct wire."""
    global _PAGES
    digest = hashlib.sha256(wire).hexdigest()
    if _PAGES is None or _PAGES[0] != digest:
        pages = tuple(replace(page, words=tuple(page.words)) for page in extract_pages(wire))
        _PAGES = (digest, pages)
    return _PAGES[1]


def _parse_pdf(wire: bytes) -> list[dict[str, Any]]:
    """The real path: PDF bytes → RosterRecords as dicts (page_number dropped —
    a layout artifact, not a fact about the member)."""
    report = parse_district_pages_reporting(_pages(wire))
    rows = []
    for record in report.records:
        row = asdict(record)
        row.pop("page_number", None)
        rows.append(row)
    return rows


def _parse_officers(wire: bytes) -> list[dict[str, Any]]:
    """The real path: PDF bytes → the *Presidents of the Senate* rows (page_number dropped).

    A line the parser could not place fails the staging rather than leaving a holder out of
    the table: the table is short and curated against (``conformed.presidents``), so a parse
    regression must stop the build, not publish a shorter office."""
    report = parse_president_pages(_pages(wire))
    if report.unparsed:
        raise ValueError(f"roster officers table unparsed: {list(report.unparsed)}")
    rows = []
    for record in report.records:
        row = asdict(record)
        row.pop("page_number", None)
        rows.append(row)
    return rows


def _newest(store: RawStore) -> tuple[str, str, bytes] | None:
    """``(resource id, revision, wire)`` of the newest archived roster revision."""
    candidates = {
        rid: entry
        for rid, entry in store.latest().items()
        if rid.startswith(ROSTER_RESOURCE_PREFIX)
    }
    if not candidates:
        return None
    newest_id = max(candidates, key=lambda rid: candidates[rid]["fetched_at"])
    revision = newest_id.removeprefix(ROSTER_RESOURCE_PREFIX)
    return newest_id, revision, store.object_path(candidates[newest_id]["sha256"]).read_bytes()


def roster_rows(
    store: RawStore, *, parse: Callable[[bytes], list[dict[str, Any]]] = _parse_pdf
) -> list[dict[str, Any]]:
    """Member-year rows from the newest archived roster revision."""
    newest = _newest(store)
    if newest is None:
        return []
    newest_id, revision, wire = newest
    citation = _provenance(store, newest_id)
    return [{"revision": revision, **row, **citation} for row in parse(wire)]


def roster_officer_rows(
    store: RawStore, *, parse: Callable[[bytes], list[dict[str, Any]]] = _parse_officers
) -> list[dict[str, Any]]:
    """The *Presidents of the Senate* rows from the same newest revision (#479), in the
    schema's column order."""
    newest = _newest(store)
    if newest is None:
        return []
    newest_id, revision, wire = newest
    citation = _provenance(store, newest_id)
    return [{"revision": revision, **row, **citation} for row in parse(wire)]
