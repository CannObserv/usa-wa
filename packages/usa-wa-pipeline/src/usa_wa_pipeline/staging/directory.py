"""Telephone directory staging rows (#678): archived editions → the committee officers each prints.

Each edition of the Legislature's *Telephone Directory and Committee Assignments* prints, per
chamber, the membership of its standing committees, the officers titled inline or starred
against a legend (``leg_documents.directory_officers``). An edition is a published snapshot:
it says who held a title, never since when (#678's pre-flight correction 1). It prints a year
and a session, never a day, so a row carries the **printed year** and its **biennium**, and
no date.

**One wire stands for its edition.** Every edition in the archive holds one digest (#648 has
re-fetched none), so there is no issue to rank as #675 ranks a Journal's. A second digest of
one edition would be a second label in the store, and staged as its own edition, so it shows.

**The editions labelled 1991 on** (:data:`FIRST_EDITION_YEAR`): the owner split #650b at 1991
(2026-12-04); #681 reads 1929 → 1990 with this parser, and lowers the floor. The floor reads
the archive's label only to choose which editions to lay out, a cost decision: an edition's
biennium is always the year it prints.

**Names only, never an id**, as #675's Journal rows: the committee and the member are joined
in the conformed tier (``conformed.listed``). A title is read by the reader CAS signatures use
(:func:`~usa_wa_adapter_legislature.committee_actions.officers.classify_position`), so a
qualified title keys as CAS keys it.

**A row that names no officer is staged with its refusal, never dropped:**

- ``title_unrecognized`` / ``not_an_officer`` — the title, as for a CAS signer (stars no
  curated legend explains are an unrecognized title);
- ``size_mismatch`` / ``reading_ambiguous`` — a block the parser refused, one row for it;
- ``entry_unreadable`` — an officer whose name, or title beside its stars, the OCR garbled;
  and a name the OCR garbled with no title read, whose title may be the stars garbled with
  it (``"5ehlin``): counted, never taken for a plain member;
- ``line_unplaced`` — a printed line inside a list that belongs to no block (a head whose
  size the OCR broke), one row for it, its text in ``unplaced_line``;
- ``chamber_unread`` / ``year_unread`` — the list's heading states neither readably;
- ``list_unread`` — the edition reads no list (or is no readable PDF): one row for it;
- ``listed_twice`` — one name under one title twice in an edition, one row for both.

A plain member stages nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from typing import Any

from clearinghouse_core.rawstore import RawStore
from clearinghouse_domain_legislative.membership_types import MEMBERSHIP_PRINCIPAL
from clearinghouse_domain_legislative.terms import biennium_for_date
from usa_wa_adapter_legislature.committee_actions.officers import (
    UnrecognizedTitle,
    classify_position,
)
from usa_wa_adapter_legislature.leg_documents.directory_officers import (
    LEGENDS,
    OCR_STARS,
    PROBLEM_ENTRY_UNREADABLE,
    PROBLEM_READING_AMBIGUOUS,
    PROBLEM_SIZE_MISMATCH,
    DirectoryEdition,
    DirectoryList,
    Legend,
    ListedCommittee,
    ListedEntry,
    StarReadings,
    read_directory,
)
from usa_wa_adapter_legislature.leg_documents.journal_officers import PROBLEM_LINE_UNPLACED
from usa_wa_adapter_legislature.leg_documents.resources import (
    DIRECTORY_RESOURCE_PREFIX,
    parse_resource_id,
)
from usa_wa_adapter_legislature.role_keys import qualifier_slug
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA
from usa_wa_pipeline.staging.common import provenance as _provenance

#: An edition's bytes, its curated legends (chamber → legend) and OCR readings of stars
#: (chamber → glyph → stars) → its lists; ``None`` where it is no readable PDF.
Reader = Callable[..., DirectoryEdition | None]

#: The first edition year this part reads (owner, 2026-12-04: "Split at 1991").
FIRST_EDITION_YEAR = 1991

#: One row per printed officer of each edition. ``edition`` is the archive's label for it;
#: ``chamber``, ``printed_year`` and ``biennium`` are read from the document. ``printed_name``
#: is the name as printed (``L. Smith``, ``Wilson, C.``), ``position`` the title as printed (a
#: starred entry's is its curated legend's). ``officer_kind`` is null with ``refusal`` set for a
#: row that names no officer; ``unplaced_line`` is the text of a ``line_unplaced`` row.
DIRECTORY_OFFICER_SCHEMA = {
    "edition": "VARCHAR",
    "chamber": "VARCHAR",
    "printed_year": "BIGINT",
    "biennium": "VARCHAR",
    "committee_name": "VARCHAR",
    "committee_size": "BIGINT",
    "printed_name": "VARCHAR",
    "surname": "VARCHAR",
    "initials": "VARCHAR",
    "position": "VARCHAR",
    "officer_kind": "VARCHAR",
    "qualifier": "VARCHAR",
    "qualifier_slug": "VARCHAR",
    "refusal": "VARCHAR",
    "membership_type": "VARCHAR",
    "unplaced_line": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
DIRECTORY_OFFICER_COLUMNS = list(DIRECTORY_OFFICER_SCHEMA)

REFUSAL_TITLE_UNRECOGNIZED = "title_unrecognized"
REFUSAL_NOT_AN_OFFICER = "not_an_officer"
REFUSAL_CHAMBER_UNREAD = "chamber_unread"
REFUSAL_YEAR_UNREAD = "year_unread"
REFUSAL_LISTED_TWICE = "listed_twice"
REFUSAL_LIST_UNREAD = "list_unread"
#: Every refusal a staged row can carry. dbt accepts exactly these.
REFUSALS = (
    REFUSAL_TITLE_UNRECOGNIZED,
    REFUSAL_NOT_AN_OFFICER,
    PROBLEM_SIZE_MISMATCH,
    PROBLEM_READING_AMBIGUOUS,
    PROBLEM_ENTRY_UNREADABLE,
    PROBLEM_LINE_UNPLACED,
    REFUSAL_CHAMBER_UNREAD,
    REFUSAL_YEAR_UNREAD,
    REFUSAL_LISTED_TWICE,
    REFUSAL_LIST_UNREAD,
)

_BLANK_NAME = {"printed_name": None, "surname": None, "initials": None, "position": None}
_NO_TITLE = {"officer_kind": None, "qualifier": None, "qualifier_slug": None}


def _biennium(year: int | None) -> str | None:
    """The biennium a printed year falls in: an odd year opens one, an even year closes it."""
    return biennium_for_date(date(year, 7, 1)) if year is not None else None


def _title(position: str) -> dict[str, Any] | None:
    """The title columns for a printed position; ``None`` for a plain member."""
    try:
        title = classify_position(position)
    except UnrecognizedTitle:
        return {**_NO_TITLE, "refusal": REFUSAL_TITLE_UNRECOGNIZED, "membership_type": None}
    if title.excluded:
        return {**_NO_TITLE, "refusal": REFUSAL_NOT_AN_OFFICER, "membership_type": None}
    if title.kind is None:
        return None
    return {
        "officer_kind": title.kind,
        "qualifier": title.qualifier,
        "qualifier_slug": qualifier_slug(title.qualifier) if title.qualifier else None,
        "refusal": None,
        "membership_type": title.membership_type or MEMBERSHIP_PRINCIPAL,
    }


def _list_refusal(listed: DirectoryList) -> str | None:
    """Why none of a list's rows can name an officer, or ``None``."""
    if listed.chamber is None:
        return REFUSAL_CHAMBER_UNREAD
    if listed.year is None:
        return REFUSAL_YEAR_UNREAD
    return None


def _named(entry: ListedEntry) -> dict[str, Any]:
    return {
        "printed_name": entry.printed,
        "surname": entry.surname,
        "initials": entry.initials,
        "position": entry.position,
    }


def _entry_row(
    entry: ListedEntry, block: dict[str, Any], list_refusal: str | None
) -> dict[str, Any] | None:
    """One officer's row; ``None`` for a plain member."""
    if entry.position is None and entry.problem == PROBLEM_ENTRY_UNREADABLE:
        return {**block, **_named(entry), **_NO_TITLE, "refusal": list_refusal or entry.problem}
    if entry.position is None:
        return None
    title = _title(entry.position)
    if title is None:
        return None
    refusal = list_refusal or entry.problem or title["refusal"]
    row = {**block, **_named(entry), **title, "refusal": refusal}
    if refusal is not None:
        row["membership_type"] = None
        if refusal != PROBLEM_ENTRY_UNREADABLE:
            row.update(_NO_TITLE)
    return row


def _committee_rows(
    committee: ListedCommittee, base: dict[str, Any], list_refusal: str | None
) -> list[dict[str, Any]]:
    block = {**base, "committee_name": committee.name, "committee_size": committee.size}
    if committee.problem is not None:
        return [{**block, **_BLANK_NAME, **_NO_TITLE, "refusal": committee.problem}]
    rows = [_entry_row(entry, block, list_refusal) for entry in committee.entries]
    return [row for row in rows if row is not None]


def _row_key(row: dict[str, Any]) -> tuple[Any, ...]:
    """The model's key within an edition (``stg_directory_committee_officers_key``)."""
    return (
        row["chamber"],
        row.get("committee_name"),
        row.get("printed_name"),
        row.get("officer_kind") or row.get("position") or row.get("refusal"),
        row.get("qualifier_slug"),
        row.get("unplaced_line"),
    )


def _once_each(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row a key, across the edition's lists: a name under one title twice is one row
    refused ``listed_twice``; a refused block or an unplaced line twice is one row keeping its
    own refusal. Two rows on one key would break the model's key and abort the night."""
    kept: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        key = _row_key(row)
        if key in kept and kept[key]["printed_name"] is not None:
            kept[key] = {
                **kept[key],
                **_NO_TITLE,
                "refusal": REFUSAL_LISTED_TWICE,
                "membership_type": None,
            }
        elif key not in kept:
            kept[key] = row
    return list(kept.values())


def _list_rows(listed: DirectoryList, edition: str) -> list[dict[str, Any]]:
    base = {
        "edition": edition,
        "chamber": listed.chamber,
        "printed_year": listed.year,
        "biennium": _biennium(listed.year),
        "unplaced_line": None,
    }
    refusal = _list_refusal(listed)
    rows = [row for c in listed.committees for row in _committee_rows(c, base, refusal)]
    rows += [
        {
            **base,
            "committee_name": None,
            "committee_size": None,
            **_BLANK_NAME,
            **_NO_TITLE,
            "refusal": PROBLEM_LINE_UNPLACED,
            "unplaced_line": line,
        }
        for line in listed.unplaced
    ]
    return rows


def _edition_year(stem: str) -> int | None:
    head = stem[:4]
    return int(head) if head.isdigit() else None


def _unread_row(edition: str) -> dict[str, Any]:
    row = {column: None for column in DIRECTORY_OFFICER_COLUMNS}
    return {**row, "edition": edition, "refusal": REFUSAL_LIST_UNREAD}


def directory_officer_rows(
    store: RawStore,
    *,
    read: Reader = read_directory,
    legends: Mapping[str, Mapping[str, Legend]] = LEGENDS,
    ocr_stars: Mapping[str, Mapping[str, StarReadings]] = OCR_STARS,
) -> list[dict[str, Any]]:
    """``legdir:<edition>:<sha12>`` wires → one row per printed officer, from each edition
    labelled :data:`FIRST_EDITION_YEAR` on (#678). Edition-sorted, then in printed order."""
    rows: list[dict[str, Any]] = []
    for resource_id, entry in sorted(store.latest().items()):
        if not resource_id.startswith(DIRECTORY_RESOURCE_PREFIX):
            continue
        edition = parse_resource_id(resource_id).stem
        year = _edition_year(edition)
        if year is None or year < FIRST_EDITION_YEAR:
            continue
        wire = store.object_path(entry["sha256"]).read_bytes()
        read_edition = read(
            wire, legends=legends.get(edition, {}), ocr_stars=ocr_stars.get(edition, {})
        )
        listed = [] if read_edition is None else list(read_edition.lists)
        found = _once_each([row for one in listed for row in _list_rows(one, edition)])
        if not any(one.committees for one in listed):
            found = [_unread_row(edition)]
        provenance = _provenance(store, resource_id)
        rows += [
            {**{c: row.get(c) for c in DIRECTORY_OFFICER_COLUMNS}, **provenance} for row in found
        ]
    return rows
