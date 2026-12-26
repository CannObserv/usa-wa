"""Committee-meeting staging row-builders (#67): the archived ``committee-meetings:`` wires →
one row per meeting, keyed ``AgendaId``, and one per (meeting, committee).

``stg_wsl_meetings`` (:mod:`usa_wa_pipeline.staging.wsl`) keeps the raw committee refs per
window, which ``organizations`` and ``citations`` read; these two are the meetings themselves.

**One copy per meeting.** The archive's windows overlap (the calendar-year ones from before
#597 beside the filing windows), so a meeting may be listed by several wires. Two rules, both
on fetch time:

- The newest wire that lists a meeting supplies its row.
- The newest wire whose window covers a day is the authority for that day (owner,
  2026-12-26), so a meeting it no longer lists is withdrawn, whatever a frozen window says.

WSL's clock is Pacific and serves no offset: meetings start at 13:30 and 08:00 in January and
in July alike. ``Address`` (always ``<City>, <State>``) and ``ZipCode`` (always 0) carry
nothing, so neither is staged.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature import parsing
from usa_wa_adapter_legislature.meetings.windows import (
    COMMITTEE_MEETINGS_RESOURCE_PREFIX,
    parse_meetings_resource_id,
)
from usa_wa_common.legislative_calendar import filing_biennium_on
from usa_wa_pipeline.staging.common import (
    PROVENANCE_SCHEMA,
    pacific_moment,
    provenance,
    text,
    trimmed,
)
from usa_wa_pipeline.staging.wsl import committee_refs

Parser = Callable[[bytes], list[dict[str, Any]]]

COMMITTEE_MEETING_SCHEMA = {
    "biennium": "VARCHAR",
    "agenda_id": "VARCHAR",
    "agency": "VARCHAR",
    "committee_type": "VARCHAR",
    "meeting_date": "DATE",
    "starts_at": "TIMESTAMP",
    "cancelled": "BOOLEAN",
    "revised_at": "TIMESTAMP",
    "room": "VARCHAR",
    "building": "VARCHAR",
    "city": "VARCHAR",
    "state": "VARCHAR",
    "contact_information": "VARCHAR",
    "notes": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
MEETING_COMMITTEE_SCHEMA = {
    "biennium": "VARCHAR",
    "agenda_id": "VARCHAR",
    "committee_wsl_id": "VARCHAR",
    "committee_agency": "VARCHAR",
    "committee_name": "VARCHAR",
    **PROVENANCE_SCHEMA,
}


@dataclass(frozen=True)
class _Listing:
    """One meeting as one wire lists it, with the biennium its day (or window) falls in."""

    resource_id: str
    biennium: str
    day: date | None
    meeting: dict[str, Any]


def _meeting_day(value: datetime | None) -> date | None:
    """The Pacific calendar day of a wire ``Date``; WSL's ``0001-01-01`` is none (#650)."""
    return None if value is None or value.year == 1 else value.date()


def _starts_at(value: datetime | None) -> datetime | None:
    """The start as a naive UTC instant. Midnight is a day with no stated time (agenda 31235,
    "following adjournment of today's House floor session"), so it is none."""
    if value is None or value.time() == time(0):
        return None
    return pacific_moment(value)


def _current_listings(store: RawStore, parse: Parser) -> Iterator[_Listing]:
    """Each meeting's current listing, in ``AgendaId`` order (the module's two rules)."""
    latest = store.latest()
    wires = sorted(
        (entry["fetched_at"], resource_id, entry["sha256"])
        for resource_id, entry in latest.items()
        if resource_id.startswith(COMMITTEE_MEETINGS_RESOURCE_PREFIX)
    )
    current: dict[int, _Listing] = {}
    for _, resource_id, sha256 in wires:
        begin, end = (moment.date() for moment in parse_meetings_resource_id(resource_id))
        # This wire is newer than every one before it, so its window's days are its to state.
        current = {
            agenda_id: listing
            for agenda_id, listing in current.items()
            if listing.day is None or not begin <= listing.day <= end
        }
        for meeting in parse(store.object_path(sha256).read_bytes()):
            day = _meeting_day(meeting["Date"])
            current[int(meeting["AgendaId"])] = _Listing(
                resource_id, filing_biennium_on(day or begin), day, meeting
            )
    for agenda_id in sorted(current):
        yield current[agenda_id]


def committee_meeting_rows(
    store: RawStore, *, parse: Parser = parsing.parse_committee_meetings
) -> list[dict[str, Any]]:
    """``committee-meetings:<begin>:<end>`` wires → one row per meeting."""
    return [
        {
            "biennium": listing.biennium,
            "agenda_id": text(listing.meeting["AgendaId"]),
            "agency": trimmed(listing.meeting.get("Agency")),
            "committee_type": trimmed(listing.meeting.get("CommitteeType")),
            "meeting_date": listing.day,
            "starts_at": _starts_at(listing.meeting["Date"]),
            "cancelled": listing.meeting.get("Cancelled"),
            "revised_at": pacific_moment(listing.meeting.get("RevisedDate")),
            "room": trimmed(listing.meeting.get("Room")),
            "building": trimmed(listing.meeting.get("Building")),
            "city": trimmed(listing.meeting.get("City")),
            "state": trimmed(listing.meeting.get("State")),
            "contact_information": trimmed(listing.meeting.get("ContactInformation")),
            "notes": trimmed(listing.meeting.get("Notes")),
            **provenance(store, listing.resource_id),
        }
        for listing in _current_listings(store, parse)
    ]


def meeting_committee_rows(
    store: RawStore, *, parse: Parser = parsing.parse_committee_meetings
) -> list[dict[str, Any]]:
    """The same listings → one row per (meeting, committee), in committee-id order."""
    rows = []
    for listing in _current_listings(store, parse):
        refs = {text(ref.get("Id")): ref for ref in committee_refs(listing.meeting)}
        for committee_id in sorted(refs, key=lambda key: key or ""):
            rows.append(
                {
                    "biennium": listing.biennium,
                    "agenda_id": text(listing.meeting["AgendaId"]),
                    "committee_wsl_id": committee_id,
                    "committee_agency": trimmed(refs[committee_id].get("Agency")),
                    "committee_name": trimmed(refs[committee_id].get("Name")),
                    **provenance(store, listing.resource_id),
                }
            )
    return rows
