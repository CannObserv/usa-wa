"""Day-one Journal staging rows (#695): each Senate Journal's presiding President.

The President of the Senate calls the Senate to order on a session's first day, and the
Journal's opening names them; the President signs its last page
(:mod:`~usa_wa_adapter_legislature.leg_documents.journal_presiding`). That is the sighting
the conformed tier opens a President span on for a biennium no members PDF prints yet
(``conformed.presidents``).

**One issue stands for its Journal**, ranked as #675 ranks them
(:func:`~usa_wa_pipeline.staging.journal.ranked_issues`): the latest by the document's own
modification date, never fetch order. Issues are read in that order until one reads a
President, and none after it; one that reads none gives way, and ``latest_issue`` says so.

**Names only, never an id.** The holder is joined in the conformed tier, through the curated
``PRESIDENT_HOLDERS`` (#479), exact or the build fails. A House Journal stages nothing: its day
one has no President of the Senate to open it. **A Senate Journal that reads no President is
staged with its refusal, never dropped** — one row, at its latest issue:

- ``no_opening`` / ``unsigned`` / ``name_conflict`` / ``untitled`` — the reader's;
- ``chamber_unread`` / ``day_unread`` — the document states neither readably;
- ``unreadable`` — no issue is a readable PDF.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.leg_documents.journal_officers import (
    CHAMBER_HOUSE,
    CHAMBER_SENATE,
    document_modified_at,
)
from usa_wa_adapter_legislature.leg_documents.journal_presiding import (
    PROBLEM_NAME_CONFLICT,
    PROBLEM_NO_OPENING,
    PROBLEM_UNSIGNED,
    PROBLEM_UNTITLED,
    PresidingReading,
    read_journal_presiding,
)
from usa_wa_common.legislative_calendar import term_biennium_on
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA
from usa_wa_pipeline.staging.common import provenance as _provenance
from usa_wa_pipeline.staging.journal import (
    REFUSAL_CHAMBER_UNREAD,
    REFUSAL_DAY_UNREAD,
    Dater,
    ranked_issues,
)

#: An issue's bytes → its presiding President, ``None`` where it is no readable PDF.
Reader = Callable[[bytes], PresidingReading | None]

#: One row per Senate Journal. ``journal`` is the issue's stem; ``chamber``, ``presided_on``
#: and ``biennium`` are read from the document. ``printed_name`` and ``title`` are the
#: opening's (``Denny Heck``, ``Lieutenant Governor``), ``signed_name`` the signature's; the
#: first two are null with ``refusal`` set. ``revisions`` counts the Journal's archived issues;
#: ``resource_id`` is the standing one's, and ``latest_issue`` says whether that is the latest.
PRESIDING_SCHEMA = {
    "journal": "VARCHAR",
    "chamber": "VARCHAR",
    "biennium": "VARCHAR",
    "presided_on": "DATE",
    "printed_name": "VARCHAR",
    "title": "VARCHAR",
    "signed_name": "VARCHAR",
    "refusal": "VARCHAR",
    "revisions": "BIGINT",
    "latest_issue": "BOOLEAN",
    **PROVENANCE_SCHEMA,
}
PRESIDING_COLUMNS = list(PRESIDING_SCHEMA)

REFUSAL_UNREADABLE = "unreadable"
#: Every refusal a staged row can carry. dbt accepts exactly these.
REFUSALS = (
    PROBLEM_NO_OPENING,
    PROBLEM_UNSIGNED,
    PROBLEM_NAME_CONFLICT,
    PROBLEM_UNTITLED,
    REFUSAL_CHAMBER_UNREAD,
    REFUSAL_DAY_UNREAD,
    REFUSAL_UNREADABLE,
)


def _refusal(reading: PresidingReading | None) -> str | None:
    """Why this issue names no President whose day is known, or ``None``."""
    if reading is None:
        return REFUSAL_UNREADABLE
    if reading.chamber is None:
        return REFUSAL_CHAMBER_UNREAD
    if reading.day is None:
        return REFUSAL_DAY_UNREAD
    return reading.problem


def _row(stem: str, reading: PresidingReading | None, revisions: int, latest: bool):
    day = reading.day if reading is not None else None
    refusal = _refusal(reading)
    named = refusal is None and reading is not None
    return {
        "journal": stem,
        "chamber": reading.chamber if reading is not None else None,
        "biennium": term_biennium_on(day) if day is not None else None,
        "presided_on": day,
        "printed_name": reading.printed_name if named else None,
        "title": reading.title if named else None,
        "signed_name": reading.signed_name if reading is not None else None,
        "refusal": refusal,
        "revisions": revisions,
        "latest_issue": latest,
    }


def presiding_rows(
    store: RawStore,
    *,
    read: Reader = read_journal_presiding,
    modified: Dater = document_modified_at,
) -> list[dict[str, Any]]:
    """``legjournal:<stem>:<sha12>`` wires → one row per Senate Journal (#695), from its
    standing issue, or its latest issue's refusal. Journal-sorted."""
    rows: list[dict[str, Any]] = []
    for stem, issues in sorted(ranked_issues(store, modified).items()):
        first: PresidingReading | None = None
        row: dict[str, Any] | None = None
        house = False
        for index, issue in enumerate(issues):
            reading = read(store.object_path(issue.sha256).read_bytes())
            if reading is not None and reading.chamber == CHAMBER_HOUSE:
                house = True
                break
            first = reading if index == 0 else first
            if reading is not None and reading.chamber == CHAMBER_SENATE:
                if _refusal(reading) is None:
                    row = {
                        **_row(stem, reading, len(issues), index == 0),
                        **_provenance(store, issue.resource_id),
                    }
                    break
        if house:
            continue
        if row is None:
            row = {
                **_row(stem, first, len(issues), True),
                **_provenance(store, issues[0].resource_id),
            }
        rows.append({column: row.get(column) for column in PRESIDING_COLUMNS})
    return rows
