"""Committee-meeting staging row-builders (#67): the archived ``committee-meetings:`` wires →
one row per meeting ever listed, keyed ``AgendaId``, and one per (meeting, committee).

``stg_wsl_meetings`` (:mod:`usa_wa_pipeline.staging.wsl`) keeps the raw committee refs per
window, which ``organizations`` and ``citations`` read; these two are the meetings themselves.

**Every archived fetch is replayed, in order** (:func:`_replay`), because the newest wires alone
lose a meeting WSL took down, and the public record must not (owner, 2026-12-26):

- A meeting's row is its newest listing, whichever window lists it. Windows overlap: the
  calendar-year ones from before #597 stay beside the filing windows.
- The newest fetch whose window covers a day is the authority for that day. A meeting it does
  not list is ``withdrawn``: kept as last listed, with when it was last listed, when it was
  first missing, and the wire that shows it. One listed again is not withdrawn.
- ``withdrawn`` says the listing ended, never why. WSL usually flags a meeting ``Cancelled``
  and keeps listing it; ``cancelled`` stays what WSL last said.

**A meeting's biennium is WSL's** (owner, 2026-12-29). A meeting carries none, but its agenda
items do, and WSL moves that label on the first day of session: 2025-26 on 2027-01-07, 2027-28 on
2027-01-11. That is :func:`term_biennium_on`, not the filing window its wire was asked for, so
December's meetings before a new Legislature belong to the outgoing one.

WSL's clock is Pacific and serves no offset: meetings start at 13:30 and 08:00 in January and
in July alike. ``Address`` (always ``<City>, <State>``) and ``ZipCode`` (always 0) carry
nothing, so neither is staged.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time
from typing import Any

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature import parsing
from usa_wa_adapter_legislature.meetings.windows import (
    COMMITTEE_MEETINGS_RESOURCE_PREFIX,
    parse_meetings_resource_id,
)
from usa_wa_common.legislative_calendar import filing_biennium_on, term_biennium_on
from usa_wa_pipeline.staging.common import (
    PROVENANCE_SCHEMA,
    ok_fetches,
    pacific_moment,
    provenance,
    text,
    trimmed,
)
from usa_wa_pipeline.staging.wsl import committee_refs

Parser = Callable[[bytes], list[dict[str, Any]]]
IdScan = Callable[[bytes], frozenset[int]]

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
    "withdrawn": "BOOLEAN",
    "last_listed_at": "TIMESTAMP",
    "withdrawn_seen_at": "TIMESTAMP",
    "wire_sha256": "VARCHAR",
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
class _Sighting:
    """A meeting's newest listing: which wire, when last fetched, and the first fetch that
    should have listed it since and did not."""

    resource_id: str
    sha256: str
    last_listed_at: str
    withdrawn_seen_at: str | None = None


@dataclass(frozen=True)
class _Listing:
    """One meeting as its newest listing gives it, with the biennium its day (or window)
    falls in."""

    sighting: _Sighting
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


def _utc(fetched_at: str | None) -> datetime | None:
    """A manifest timestamp as a naive UTC instant, as every staged TIMESTAMP is."""
    if fetched_at is None:
        return None
    return datetime.fromisoformat(fetched_at).astimezone(UTC).replace(tzinfo=None)


class _Wires:
    """The archived meeting wires, each scanned and each parsed at most once."""

    def __init__(self, store: RawStore, parse: Parser, agenda_ids: IdScan) -> None:
        self._store = store
        self._parse = parse
        self._scan = agenda_ids
        self._ids: dict[str, frozenset[int] | None] = {}
        self._meetings: dict[str, dict[int, dict[str, Any]]] = {}

    def ids(self, sha256: str) -> frozenset[int] | None:
        """Every ``AgendaId`` a wire lists, without parsing it; ``None`` for an archived benign
        fault (#82), whose no bytes state nothing."""
        if sha256 not in self._ids:
            wire = self._read(sha256)
            self._ids[sha256] = self._scan(wire) if wire else None
        return self._ids[sha256]

    def meeting(self, sha256: str, agenda_id: int) -> dict[str, Any]:
        """One meeting as a wire lists it. A scan that disagrees with the parse is refused:
        it would read listed meetings as withdrawn."""
        if sha256 not in self._meetings:
            parsed = {int(m["AgendaId"]): m for m in self._parse(self._read(sha256))}
            if parsed.keys() != self.ids(sha256):
                raise ValueError(f"wire {sha256}: the AgendaId scan disagrees with the parse")
            self._meetings[sha256] = parsed
        return self._meetings[sha256][agenda_id]

    def _read(self, sha256: str) -> bytes:
        return self._store.object_path(sha256).read_bytes()


def _replay(store: RawStore, wires: _Wires) -> dict[int, _Sighting]:
    """Every meeting ever listed → its newest sighting, over every fetch in order."""
    sightings: dict[int, _Sighting] = {}
    for fetched_at, resource_id, sha256 in ok_fetches(store, COMMITTEE_MEETINGS_RESOURCE_PREFIX):
        listed = wires.ids(sha256)
        if listed is None:
            continue
        begin, end = (moment.date() for moment in parse_meetings_resource_id(resource_id))
        for agenda_id, seen in sightings.items():
            if agenda_id in listed or seen.withdrawn_seen_at is not None:
                continue
            day = _meeting_day(wires.meeting(seen.sha256, agenda_id)["Date"])
            covered = resource_id == seen.resource_id if day is None else begin <= day <= end
            if covered:
                sightings[agenda_id] = replace(seen, withdrawn_seen_at=fetched_at)
        for agenda_id in listed:
            sightings[agenda_id] = _Sighting(resource_id, sha256, fetched_at)
    return sightings


def _listings(store: RawStore, parse: Parser, agenda_ids: IdScan) -> Iterator[_Listing]:
    """Each meeting ever listed, as its newest listing gives it, in ``AgendaId`` order."""
    wires = _Wires(store, parse, agenda_ids)
    for agenda_id, sighting in sorted(_replay(store, wires).items()):
        meeting = wires.meeting(sighting.sha256, agenda_id)
        day = _meeting_day(meeting["Date"])
        opened = parse_meetings_resource_id(sighting.resource_id)[0].date()
        # A window opens in December, so its own label is the filing calendar's.
        biennium = term_biennium_on(day) if day else filing_biennium_on(opened)
        yield _Listing(sighting, biennium, day, meeting)


def _withdrawal(sighting: _Sighting) -> dict[str, Any]:
    """The withdrawal columns; null while listed, so a nightly refetch moves no row."""
    withdrawn = sighting.withdrawn_seen_at is not None
    return {
        "withdrawn": withdrawn,
        "last_listed_at": _utc(sighting.last_listed_at) if withdrawn else None,
        "withdrawn_seen_at": _utc(sighting.withdrawn_seen_at),
        "wire_sha256": sighting.sha256 if withdrawn else None,
    }


def committee_meeting_rows(
    store: RawStore,
    *,
    parse: Parser = parsing.parse_committee_meetings,
    agenda_ids: IdScan = parsing.parse_meeting_agenda_ids,
) -> list[dict[str, Any]]:
    """``committee-meetings:<begin>:<end>`` wires → one row per meeting ever listed."""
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
            **_withdrawal(listing.sighting),
            **provenance(store, listing.sighting.resource_id),
        }
        for listing in _listings(store, parse, agenda_ids)
    ]


def meeting_committee_rows(
    store: RawStore,
    *,
    parse: Parser = parsing.parse_committee_meetings,
    agenda_ids: IdScan = parsing.parse_meeting_agenda_ids,
) -> list[dict[str, Any]]:
    """The same listings → one row per (meeting, committee), in committee-id order."""
    rows = []
    for listing in _listings(store, parse, agenda_ids):
        refs = {text(ref.get("Id")): ref for ref in committee_refs(listing.meeting)}
        for committee_id in sorted(refs, key=lambda key: key or ""):
            rows.append(
                {
                    "biennium": listing.biennium,
                    "agenda_id": text(listing.meeting["AgendaId"]),
                    "committee_wsl_id": committee_id,
                    "committee_agency": trimmed(refs[committee_id].get("Agency")),
                    "committee_name": trimmed(refs[committee_id].get("Name")),
                    **provenance(store, listing.sighting.resource_id),
                }
            )
    return rows
