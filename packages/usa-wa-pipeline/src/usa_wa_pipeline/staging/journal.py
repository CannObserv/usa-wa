"""Day-one Journal staging rows (#675): archived issues → the adopted committee officers.

Each chamber adopts its standing committees on a session's first day, and its Journal prints
the list. The Legislature re-issues a Journal under a new media key, so one Journal
(``sj_25_001``) is several archived resources, one per issue.

**One issue stands for its Journal: the latest by the document's own modification date**
(:func:`~usa_wa_adapter_legislature.leg_documents.journal_officers.document_modified_at`),
never by fetch order, which says nothing: #648 fetched the newest issue first. An issue that
dates nothing never outranks one that does; issues modified together stand by digest, so the
choice is stable. The ranking reads each issue's metadata only, and **only the standing issue
is parsed** (~40 s an issue, #675 CR 4): #675 diffed every 2025 issue's officer section once,
and they agree. An issue that reads no list (no block found, or no readable PDF) gives way to
the next by rank, and ``latest_issue`` is false on every row it stages, so a re-issue the
reader cannot read is never a Journal silently lost (CR 3).

**Names only, never an id.** The Journal prints a committee's name and a member's surname
with the initials that tell two members apart. Staging never joins across sources
(PIPELINE.md), so the committee and the member are joined in the conformed tier
(``conformed.adopted``). A title is read by the reader CAS signatures use
(:func:`~usa_wa_adapter_legislature.committee_actions.officers.classify_position`), so a
qualified title keys as CAS keys it.

**A row that dates nothing is staged with its refusal, never dropped:**

- ``title_unrecognized`` / ``not_an_officer`` — the title, as for a CAS signer;
- ``size_mismatch`` / ``entry_unreadable`` / ``line_unplaced`` — a block the parser
  refused, one row for it;
- ``chamber_unread`` / ``day_unread`` — the document states neither readably;
- ``date_conflict`` — the list prints a date for itself other than the Journal's day, so it
  is not that day's adoption;
- ``list_unread`` — no archived issue reads a list: one row for the Journal, at its latest
  issue, with no committee;
- ``listed_twice`` — one name under one title twice, in one block or in a block printed
  twice, one row for both.

A plain member stages nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from clearinghouse_core.rawstore import RawStore
from clearinghouse_domain_legislative.membership_types import MEMBERSHIP_PRINCIPAL
from usa_wa_adapter_legislature.committee_actions.officers import (
    UnrecognizedTitle,
    classify_position,
)
from usa_wa_adapter_legislature.leg_documents.journal_officers import (
    PROBLEM_ENTRY_UNREADABLE,
    PROBLEM_LINE_UNPLACED,
    PROBLEM_SIZE_MISMATCH,
    AdoptedCommittee,
    AdoptedEntry,
    AdoptedList,
    document_modified_at,
    read_journal_list,
)
from usa_wa_adapter_legislature.leg_documents.resources import (
    JOURNAL_RESOURCE_PREFIX,
    parse_resource_id,
)
from usa_wa_adapter_legislature.role_keys import qualifier_slug
from usa_wa_common.legislative_calendar import term_biennium_on
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA
from usa_wa_pipeline.staging.common import provenance as _provenance

#: An issue's bytes → the list it adopts, ``None`` where it is no readable PDF.
Reader = Callable[[bytes], AdoptedList | None]
#: An issue's bytes → when the document says it was last modified.
Dater = Callable[[bytes], datetime | None]

#: One row per adopted officer of each Journal's standing issue. ``journal`` is the issue's
#: stem (the archive's own label); ``chamber``, ``adopted_on`` and ``biennium`` are read from
#: the document. ``printed_name`` is the name as printed (``Wilson, C.``), ``position`` the
#: title as printed (a starred entry's is its legend's). ``officer_kind`` is null with
#: ``refusal`` set for a row that dates nothing. ``revisions`` counts the Journal's archived
#: issues; ``resource_id`` is the standing one's, and ``latest_issue`` says whether that is the
#: latest (false where a later issue read no list).
JOURNAL_OFFICER_SCHEMA = {
    "journal": "VARCHAR",
    "chamber": "VARCHAR",
    "biennium": "VARCHAR",
    "adopted_on": "DATE",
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
    "revisions": "BIGINT",
    "latest_issue": "BOOLEAN",
    **PROVENANCE_SCHEMA,
}
JOURNAL_OFFICER_COLUMNS = list(JOURNAL_OFFICER_SCHEMA)

REFUSAL_TITLE_UNRECOGNIZED = "title_unrecognized"
REFUSAL_NOT_AN_OFFICER = "not_an_officer"
REFUSAL_CHAMBER_UNREAD = "chamber_unread"
REFUSAL_DAY_UNREAD = "day_unread"
REFUSAL_DATE_CONFLICT = "date_conflict"
REFUSAL_LISTED_TWICE = "listed_twice"
REFUSAL_LIST_UNREAD = "list_unread"
#: Every refusal a staged row can carry: the title's, the parser's for a block, the
#: Journal's own, and a doubled entry's. dbt accepts exactly these.
REFUSALS = (
    REFUSAL_TITLE_UNRECOGNIZED,
    REFUSAL_NOT_AN_OFFICER,
    PROBLEM_SIZE_MISMATCH,
    PROBLEM_ENTRY_UNREADABLE,
    PROBLEM_LINE_UNPLACED,
    REFUSAL_CHAMBER_UNREAD,
    REFUSAL_DAY_UNREAD,
    REFUSAL_DATE_CONFLICT,
    REFUSAL_LISTED_TWICE,
    REFUSAL_LIST_UNREAD,
)

_UNDATED = datetime.min.replace(tzinfo=UTC)


@dataclass(frozen=True)
class _Issue:
    """One archived issue of a Journal, ranked and not yet read."""

    resource_id: str
    sha12: str
    sha256: str
    modified_at: datetime | None

    @property
    def rank(self) -> tuple[bool, datetime, str]:
        """What orders a Journal's issues: dated before undated, then the later
        modification, then the digest (arbitrary, and stable)."""
        return (self.modified_at is not None, self.modified_at or _UNDATED, self.sha12)


def _journal_refusal(adopted: AdoptedList) -> str | None:
    """Why none of this issue's rows can date a tenure, or ``None``."""
    if adopted.chamber is None:
        return REFUSAL_CHAMBER_UNREAD
    if adopted.day is None:
        return REFUSAL_DAY_UNREAD
    if adopted.list_as_of is not None and adopted.list_as_of != adopted.day:
        return REFUSAL_DATE_CONFLICT
    return None


def _title(position: str) -> dict[str, Any] | None:
    """The title columns for a printed position; ``None`` for a plain member."""
    refused = {"officer_kind": None, "qualifier": None, "qualifier_slug": None}
    try:
        title = classify_position(position)
    except UnrecognizedTitle:
        return {**refused, "refusal": REFUSAL_TITLE_UNRECOGNIZED, "membership_type": None}
    if title.excluded:
        return {**refused, "refusal": REFUSAL_NOT_AN_OFFICER, "membership_type": None}
    if title.kind is None:
        return None
    return {
        "officer_kind": title.kind,
        "qualifier": title.qualifier,
        "qualifier_slug": qualifier_slug(title.qualifier) if title.qualifier else None,
        "refusal": None,
        "membership_type": title.membership_type or MEMBERSHIP_PRINCIPAL,
    }


def _refused(row: dict[str, Any], refusal: str) -> dict[str, Any]:
    return {
        **row,
        "officer_kind": None,
        "qualifier": None,
        "qualifier_slug": None,
        "refusal": refusal,
        "membership_type": None,
    }


def _committee_rows(
    committee: AdoptedCommittee, base: dict[str, Any], journal_refusal: str | None
) -> list[dict[str, Any]]:
    """One block's rows: an officer each, or the one row naming why the block was refused."""
    block = {**base, "committee_name": committee.name, "committee_size": committee.size}
    blank = {"printed_name": None, "surname": None, "initials": None, "position": None}
    if committee.problem is not None:
        return [_refused({**block, **blank}, committee.problem)]
    rows: list[dict[str, Any]] = []
    for entry in committee.entries:
        title = _title(entry.position) if entry.position is not None else None
        if title is None:
            continue
        row = {**block, **_named(entry), **title}
        rows.append(_refused(row, journal_refusal) if journal_refusal is not None else row)
    return rows


def _row_key(row: dict[str, Any]) -> tuple[Any, ...]:
    """The model's key within a Journal (``stg_journal_committee_officers_key``)."""
    return (
        row["committee_name"],
        row["printed_name"],
        row["officer_kind"] or row["position"] or row["refusal"],
        row["qualifier_slug"],
    )


def _once_each(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row a key: a name under one title twice, in one block or a block printed twice,
    is one row refused ``listed_twice``. Two rows on one key would break the model's key and
    abort the night, and the join could not tell them apart."""
    kept: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        key = _row_key(row)
        kept[key] = _refused(kept[key], REFUSAL_LISTED_TWICE) if key in kept else row
    return list(kept.values())


def _named(entry: AdoptedEntry) -> dict[str, Any]:
    return {
        "printed_name": entry.printed,
        "surname": entry.surname,
        "initials": entry.initials,
        "position": entry.position,
    }


def ranked_issues(store: RawStore, modified: Dater) -> dict[str, list[_Issue]]:
    """Every archived issue, grouped by its Journal's stem, latest first (#695 ranks the
    presiding President's issues by it too)."""
    by_journal: dict[str, list[_Issue]] = {}
    for resource_id, entry in sorted(store.latest().items()):
        if not resource_id.startswith(JOURNAL_RESOURCE_PREFIX):
            continue
        resource = parse_resource_id(resource_id)
        stamp = modified(store.object_path(entry["sha256"]).read_bytes())
        by_journal.setdefault(resource.stem, []).append(
            _Issue(resource_id, resource.sha12, entry["sha256"], stamp)
        )
    return {
        stem: sorted(issues, key=lambda issue: issue.rank, reverse=True)
        for stem, issues in by_journal.items()
    }


def _standing(
    store: RawStore, issues: list[_Issue], read: Reader
) -> tuple[_Issue, AdoptedList] | None:
    """The first issue, by rank, that reads a list; ``None`` if none does."""
    for issue in issues:
        adopted = read(store.object_path(issue.sha256).read_bytes())
        if adopted is not None and adopted.committees:
            return issue, adopted
    return None


def _unread_row(stem: str, issues: list[_Issue]) -> dict[str, Any]:
    """The one row naming a Journal no issue reads a list from."""
    row = {column: None for column in JOURNAL_OFFICER_COLUMNS}
    return {
        **row,
        "journal": stem,
        "refusal": REFUSAL_LIST_UNREAD,
        "revisions": len(issues),
        "latest_issue": True,
    }


def journal_officer_rows(
    store: RawStore,
    *,
    read: Reader = read_journal_list,
    modified: Dater = document_modified_at,
) -> list[dict[str, Any]]:
    """``legjournal:<stem>:<sha12>`` wires → one row per adopted officer, from each Journal's
    standing issue (#675). Journal-sorted, then in printed order."""
    rows: list[dict[str, Any]] = []
    for stem, issues in sorted(ranked_issues(store, modified).items()):
        found = _standing(store, issues, read)
        if found is None:
            rows.append({**_unread_row(stem, issues), **_provenance(store, issues[0].resource_id)})
            continue
        standing, adopted = found
        base = {
            "journal": stem,
            "chamber": adopted.chamber,
            "biennium": term_biennium_on(adopted.day) if adopted.day else None,
            "adopted_on": adopted.day,
            "revisions": len(issues),
            "latest_issue": standing is issues[0],
        }
        refusal = _journal_refusal(adopted)
        listed = [
            row
            for committee in adopted.committees
            for row in _committee_rows(committee, base, refusal)
        ]
        for row in _once_each(listed):
            rows.append(
                {
                    **{column: row.get(column) for column in JOURNAL_OFFICER_COLUMNS},
                    **_provenance(store, standing.resource_id),
                }
            )
    return rows
